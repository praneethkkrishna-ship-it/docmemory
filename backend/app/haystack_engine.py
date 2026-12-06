"""Local AI engine built on Haystack (https://haystack.deepset.ai) - no data leaves your servers.

  LLM          Haystack OllamaChatGenerator  -> Ollama (default qwen3.5:2b; any tool-calling model)
  Embeddings   Haystack OllamaDocument/TextEmbedder -> Ollama nomic-embed-text
  Speech       faster-whisper (CTranslate2 Whisper) for meeting recordings
  Chat agent   Haystack Agent + Tools (run_sql / search_memory / read_passage), see app.agent

Implements the same AIService interface as the Gemini engine (app.ai), with the same prompts and
JSON schemas (Ollama enforces the schema via `format`), so the pipeline is engine-agnostic.
Failures are raised as AIError with an actionable message - never replaced by made-up output.
"""
from __future__ import annotations

import contextlib
import contextvars
import functools
import io
import json
import logging
import threading
import time
from typing import Optional

import numpy as np

from .ai import (KNOWLEDGE_SYSTEM, LINKS_SYSTEM, KnowledgeOut, LinksOut, TranscriptOut, TranscriptSegment, Usage,
                 _wrap)
from .config import get_settings
from .llm import AIError

log = logging.getLogger("docmemory.haystack")
_whisper = None
_whisper_lock = threading.Lock()
_slots: Optional["PrioritySlot"] = None
_slots_lock = threading.Lock()


_import_lock = threading.Lock()
_imported = False


def ensure_haystack_imported() -> None:
    """Import Haystack once, under a lock. Several worker threads importing it lazily at the same moment
    hit "partially initialized module 'haystack'" (circular import during concurrent first import)."""
    global _imported
    if _imported:
        return
    with _import_lock:
        if not _imported:
            import haystack  # noqa: F401
            import haystack.components.agents  # noqa: F401
            import haystack.dataclasses  # noqa: F401
            import haystack.tools  # noqa: F401
            import haystack_integrations.components.embedders.ollama  # noqa: F401
            import haystack_integrations.components.generators.ollama  # noqa: F401
            _imported = True


_priority: contextvars.ContextVar[bool] = contextvars.ContextVar("ollama_priority", default=False)


class PrioritySlot:
    """Counting slot where high-priority callers (chat answers) go before normal ones (background
    knowledge extraction, discovery, embeddings), so a question waits at most for the one model call
    already running instead of the whole background queue. Hold it for ONE model call only, never
    around code that may call the model again (that would deadlock with one slot)."""

    def __init__(self, n: int):
        self.n = max(1, n)
        self._busy = 0
        self._waiting_hi = 0
        self._hi_sessions = 0  # answers in progress: background calls wait even between their model calls
        self._cv = threading.Condition()

    def begin_priority(self):
        with self._cv:
            self._hi_sessions += 1

    def end_priority(self):
        with self._cv:
            self._hi_sessions -= 1
            self._cv.notify_all()

    def __enter__(self):
        hi = _priority.get()
        with self._cv:
            if hi:
                self._waiting_hi += 1
            try:
                while self._busy >= self.n or (not hi and (self._waiting_hi or self._hi_sessions)):
                    self._cv.wait()
            finally:
                if hi:
                    self._waiting_hi -= 1
            self._busy += 1
        return self

    def __exit__(self, *exc):
        with self._cv:
            self._busy -= 1
            self._cv.notify_all()
        return False


@contextlib.contextmanager
def ollama_priority():
    """Marks the model calls made inside this block (in this thread / context) as high priority, and
    keeps background model calls paused until the block ends (also between the agent's steps, so a
    multi-step answer is not interleaved with minutes-long extraction calls that evict its prompt cache)."""
    slot = ollama_slot()
    token = _priority.set(True)
    slot.begin_priority()
    try:
        yield
    finally:
        slot.end_priority()
        _priority.reset(token)


def ollama_slot() -> PrioritySlot:
    """Limits concurrent Ollama requests (OLLAMA_MAX_PARALLEL): on CPU, parallel requests only slow each
    other down and hit timeouts. Callers hold no DB connection while waiting."""
    global _slots
    with _slots_lock:
        if _slots is None:
            _slots = PrioritySlot(get_settings().ollama_max_parallel)
    return _slots


def ollama_error(e: Exception, model: str) -> AIError:
    s = get_settings()
    name, text = type(e).__name__, str(e)
    if "not found" in text.lower() and "model" in text.lower():
        return AIError(f"Ollama model '{model}' is not installed. Run: ollama pull {model}", retryable=False)
    if "Connect" in name or "connection" in text.lower() or "refused" in text.lower():
        return AIError(f"Ollama is not reachable at {s.ollama_url}. Start Ollama (or the ollama container).",
                       retryable=True)
    if "Timeout" in name or "timed out" in text.lower():
        return AIError(f"Ollama did not answer within {s.ollama_timeout_s}s (model '{model}').", retryable=True)
    return AIError(f"Ollama request failed ({name})", retryable=True)


def usage_from_meta(meta: dict, model: str, t0: float) -> Usage:
    u = (meta or {}).get("usage") or {}
    p, o = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
    return Usage(model, p, o, int(u.get("total_tokens") or p + o), int((time.perf_counter() - t0) * 1000))


def chat_generator(tools=None, response_format=None, slotted: bool = False):
    """slotted=True: every run() takes the Ollama slot for that one call (used by the Agent, whose tool
    calls in between may need the slot themselves, e.g. to embed a search query)."""
    ensure_haystack_imported()
    from haystack_integrations.components.generators.ollama import OllamaChatGenerator

    s = get_settings()
    gen = OllamaChatGenerator(model=s.ollama_chat_model, url=s.ollama_url, timeout=s.ollama_timeout_s,
                              generation_kwargs={"temperature": 0.1, "num_ctx": s.ollama_num_ctx},
                              tools=tools, response_format=response_format, think=False, keep_alive="30m")
    if slotted:
        run = gen.run

        @functools.wraps(run)
        def run_in_slot(*args, **kwargs):
            from .jobs import check_stop
            check_stop()  # the user pressed Stop on this answer
            with ollama_slot():
                check_stop()
                return run(*args, **kwargs)

        gen.run = run_in_slot  # instance attribute; the Agent calls instance.run
    return gen


class HaystackAI:
    engine = "haystack"

    def __init__(self):
        ensure_haystack_imported()
        s = get_settings()
        self.model_name = f"ollama/{s.ollama_chat_model}"
        self.embed_model = f"ollama/{s.ollama_embed_model}"

    # -------------------------------------------------- structured JSON calls
    def _json_call(self, system: str, prompt: str, schema):
        from haystack.dataclasses import ChatMessage

        s = get_settings()
        t0 = time.perf_counter()
        try:
            with ollama_slot():
                out = chat_generator(response_format=schema.model_json_schema()).run(
                    messages=[ChatMessage.from_system(system), ChatMessage.from_user(prompt)])
        except Exception as e:  # noqa: BLE001
            raise ollama_error(e, s.ollama_chat_model) from None
        reply = out["replies"][0]
        usage = usage_from_meta(reply.meta, self.model_name, t0)
        try:
            return schema.model_validate_json(reply.text or ""), usage
        except Exception:
            try:  # small models sometimes wrap JSON in prose
                txt = reply.text or ""
                return schema.model_validate(json.loads(txt[txt.index("{"): txt.rindex("}") + 1])), usage
            except Exception:
                err = AIError(f"Local model '{s.ollama_chat_model}' returned invalid JSON", retryable=True)
                err.usage = usage.as_dict()  # type: ignore[attr-defined]
                raise err from None

    def extract_knowledge(self, passages: str, context: str) -> tuple[KnowledgeOut, Usage]:
        prompt = (f"Source context: {context}\n\nPassages (each starts with [PN]):\n{_wrap(passages)}\n\n"
                  "Return JSON matching the schema. 'passage' is the number N of the [PN] passage.")
        return self._json_call(KNOWLEDGE_SYSTEM, prompt, KnowledgeOut)

    def judge_links(self, pairs_text: str) -> tuple[LinksOut, Usage]:
        return self._json_call(LINKS_SYSTEM, _wrap(pairs_text) + "\n\nReturn one judgement per pair as JSON.",
                               LinksOut)

    # -------------------------------------------------- embeddings
    def embed(self, texts: list[str], task: str) -> tuple[list[np.ndarray], Usage]:
        from haystack import Document
        from haystack_integrations.components.embedders.ollama import OllamaDocumentEmbedder

        s = get_settings()
        # nomic-embed-text expects task prefixes; harmless for other models
        prefix = "search_query: " if task == "RETRIEVAL_QUERY" else "search_document: "
        t0 = time.perf_counter()
        try:
            emb = OllamaDocumentEmbedder(model=s.ollama_embed_model, url=s.ollama_url, timeout=s.ollama_timeout_s,
                                         prefix=prefix, progress_bar=False, batch_size=32)
            with ollama_slot():
                docs = emb.run(documents=[Document(content=(t[:8000] or " ")) for t in texts])["documents"]
        except Exception as e:  # noqa: BLE001
            raise ollama_error(e, s.ollama_embed_model) from None
        out = []
        for d in docs:
            v = np.asarray(d.embedding, dtype=np.float32)
            n = float(np.linalg.norm(v))
            out.append(v / n if n else v)
        return out, Usage(self.embed_model, latency_ms=int((time.perf_counter() - t0) * 1000))

    # -------------------------------------------------- speech to text
    def transcribe(self, data: bytes, mime: str, context: str) -> tuple[TranscriptOut, Usage]:
        s = get_settings()
        global _whisper
        t0 = time.perf_counter()
        try:
            from faster_whisper import WhisperModel

            with _whisper_lock:
                if _whisper is None:
                    log.info("loading whisper model %s (first use downloads it)", s.whisper_model)
                    _whisper = WhisperModel(s.whisper_model, device=s.whisper_device,
                                            compute_type=s.whisper_compute_type)
            segments, info = _whisper.transcribe(io.BytesIO(data), vad_filter=True)
            segs = [TranscriptSegment(start_s=round(x.start, 2), end_s=round(x.end, 2), speaker="Speaker",
                                      text=x.text.strip()) for x in segments if x.text.strip()]
        except ImportError:
            raise AIError("Local transcription needs faster-whisper (pip install faster-whisper).", retryable=False)
        except Exception as e:  # noqa: BLE001  (corrupt media, unsupported codec, model download failure)
            raise AIError(f"Local transcription failed ({type(e).__name__})", retryable=False) from None
        # Whisper does not identify speakers; summary/title come from knowledge extraction later.
        return (TranscriptOut(title="", summary="", language=info.language or "", duration_s=float(info.duration or 0),
                              segments=segs),
                Usage(f"whisper/{s.whisper_model}", latency_ms=int((time.perf_counter() - t0) * 1000)))


def ollama_status() -> dict:
    """Reachability and installed models (for the Settings page)."""
    import urllib.request

    s = get_settings()
    try:
        with urllib.request.urlopen(f"{s.ollama_url.rstrip('/')}/api/tags", timeout=2) as r:
            models = [m["name"] for m in json.loads(r.read()).get("models", [])]
    except Exception:
        return {"reachable": False, "url": s.ollama_url, "models": []}

    def has(m):
        return any(x == m or x == f"{m}:latest" or x.split(":")[0] == m for x in models)

    return {"reachable": True, "url": s.ollama_url, "models": models,
            "chat_model": s.ollama_chat_model, "chat_model_ready": has(s.ollama_chat_model),
            "embed_model": s.ollama_embed_model, "embed_model_ready": has(s.ollama_embed_model)}


def whisper_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
        return True
    except ImportError:
        return False
