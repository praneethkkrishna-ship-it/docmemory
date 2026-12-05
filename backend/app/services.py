"""Domain logic: ingestion pipeline, indexing, knowledge extraction, discovery, search, deletion.

Pipeline (each step is a durable, idempotent job - see app.jobs):

  upload -> extract ──┬─ pdf/image ........ pages (+ OCR) ── suggest (Gemini OCR correction, per page)
                      ├─ pptx/docx/text ... pages
                      ├─ spreadsheet ...... pages + datasets/dataset_rows
                      ├─ email ............ pages + attachments as child sources (each runs its own pipeline)
                      ├─ mailbox .......... one child email source per message
                      └─ audio/video ...... transcribe (Gemini) -> timestamped pages
          when all text is ready -> knowledge:
              1. index passages (full-text, works without AI)
              2. embed passages (Gemini embeddings)
              3. extract knowledge units + entities (Gemini, structured output)
              4. embed knowledge units, find similar older units in OTHER sources,
                 let Gemini judge the relation -> item_links + discoveries
"""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import numpy as np
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import jobs
from .ai import from_blob, get_ai, to_blob
from .config import get_settings
from .db import SessionLocal
from .extraction import UploadRejected, extract, sniff
from .llm import AIError, estimate_cost, get_suggester
from .models import (Dataset, DatasetRow, Discovery, Document, Entity, ItemEntity, ItemLink, Job, KnowledgeItem,
                     LLMUsage, Page, SearchEntry, User, UserSettings, utcnow)
from .storage import doc_prefix, get_storage

log = logging.getLogger("docmemory.pipeline")
HL_START, HL_END = "⟪", "⟫"  # ⟪ ⟫ highlight markers, rendered safely by the frontend
TEXT_JOBS = ("extract", "suggest", "transcribe")
DISCOVERY_KINDS = {"issue", "decision", "solution", "risk", "lesson", "action_item"}
# Relations must fit the item kinds, whatever the model says (small local models often pick them loosely).
SOLVING_KINDS = {"solution", "lesson", "decision"}
_GENERIC = set("""the and for with from that this these those into onto over under after before between about
are was were been being have has had not but all any can could should would will may might must its our their
risk risks issue issues problem problems delay delays delayed late again item items action actions decision decisions
solution solutions lesson lessons fact facts need needs needed new old older newer team teams project projects program
plan plans planned update updates updated week weekly data status open closed done more less than also only per
due cause caused causes impact potential current currently next last first still some such each other via""".split())
EXT = {"application/pdf": "pdf", "image/png": "png", "image/jpeg": "jpg", "text/csv": "csv", "text/plain": "txt",
       "text/markdown": "md", "message/rfc822": "eml", "application/mbox": "mbox", "audio/wav": "wav",
       "audio/mpeg": "mp3", "audio/flac": "flac", "audio/ogg": "ogg", "audio/mp4": "m4a", "video/mp4": "mp4",
       "video/webm": "webm"}


# ================================================================== upload
def _safe_filename(name: str) -> str:
    name = (name or "upload").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f<>:\"|?*]", "_", name).strip() or "upload"
    return name[:200]


def create_document(db: Session, owner_id: str, filename: str, kind: str, mime: str, data: bytes, *,
                    parent_id: Optional[str] = None, source_type: str = "upload",
                    occurred_at: Optional[datetime] = None, title: Optional[str] = None,
                    external_id: Optional[str] = None, commit: bool = True) -> Document:
    doc = Document(owner_id=owner_id, parent_id=parent_id, filename=_safe_filename(filename), kind=kind,
                   source_type=source_type, mime_type=mime, size_bytes=len(data),
                   sha256=hashlib.sha256(data).hexdigest(), storage_key="", status="queued",
                   occurred_at=occurred_at, title=title, external_id=external_id)
    db.add(doc)
    db.flush()
    ext = EXT.get(mime) or {"pptx": "pptx", "docx": "docx", "spreadsheet": "xlsx"}.get(kind, "bin")
    doc.storage_key = f"{doc_prefix(owner_id, doc.id)}/source.{ext}"
    get_storage().put(doc.storage_key, data, mime)
    jobs.enqueue(db, "extract", f"extract:{doc.id}", doc.id)
    if commit:
        db.commit()
    log.info("source %s queued (kind=%s, %d bytes)", doc.id, kind, len(data))
    return doc


# ================================================================== engine selection
def user_settings(db: Session, owner_id: str) -> UserSettings:
    """The user's engine choices (defaults from config until they change them in the UI)."""
    st = db.get(UserSettings, owner_id)
    if st is None:
        s = get_settings()
        st = UserSettings(owner_id=owner_id, ai_engine=s.default_ai_engine, ocr_engine=s.default_ocr_engine)
    return st


def ai_for(db: Session, owner_id: str):
    return get_ai(user_settings(db, owner_id).ai_engine)


# ================================================================== usage / budgets
# Budgets limit paid API spend; local (Ollama / Whisper) calls are recorded but not counted.
_PAID = LLMUsage.model.notlike("ollama/%") & LLMUsage.model.notlike("whisper/%")
def tokens_used_for_document(db: Session, doc_id: str) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(LLMUsage.total_tokens), 0))
                         .where(LLMUsage.document_id == doc_id, _PAID)) or 0)


def tokens_used_today(db: Session, owner_id: str) -> int:
    since = datetime.now(timezone.utc) - timedelta(days=1)
    return int(db.scalar(select(func.coalesce(func.sum(LLMUsage.total_tokens), 0))
                         .where(LLMUsage.owner_id == owner_id, LLMUsage.created_at >= since, _PAID)) or 0)


def check_budget(db: Session, owner_id: str, doc_id: Optional[str] = None) -> None:
    s = get_settings()
    if doc_id and tokens_used_for_document(db, doc_id) >= s.max_tokens_per_document:
        raise AIError(f"Token budget exceeded for this source (MAX_TOKENS_PER_DOCUMENT={s.max_tokens_per_document})",
                      retryable=False)
    if tokens_used_today(db, owner_id) >= s.max_tokens_per_user_per_day:
        raise AIError(f"Daily token budget exceeded (MAX_TOKENS_PER_USER_PER_DAY={s.max_tokens_per_user_per_day})",
                      retryable=False)


def record_usage(db: Session, owner_id: str, doc_id: Optional[str], purpose: str, model: str, usage: dict,
                 success: bool = True) -> None:
    db.add(LLMUsage(owner_id=owner_id, document_id=doc_id, purpose=purpose, model=model,
                    prompt_tokens=usage.get("prompt_tokens", 0), output_tokens=usage.get("output_tokens", 0),
                    total_tokens=usage.get("total_tokens", 0), latency_ms=usage.get("latency_ms", 0),
                    cost_usd=estimate_cost(usage.get("prompt_tokens", 0), usage.get("output_tokens", 0)),
                    success=success))


# ================================================================== extract
def _store_pages(db: Session, doc: Document, extracted, existing: dict[int, Page]) -> list[Page]:
    prefix = doc_prefix(doc.owner_id, doc.id)
    out = []
    for ep in extracted:
        page = existing.get(ep.page_number)
        if page is None:
            page = Page(document_id=doc.id, page_number=ep.page_number)
            db.add(page)
            existing[ep.page_number] = page
        if ep.image_png:
            key = f"{prefix}/pages/{ep.page_number:04d}.png"
            get_storage().put(key, ep.image_png, "image/png")
            page.image_key = key
        page.label, page.start_s, page.end_s = ep.label, ep.start_s, ep.end_s
        page.raw_text, page.raw_source = ep.raw_text, ep.raw_source
        page.ocr_confidence, page.extraction_ms = ep.ocr_confidence, ep.extraction_ms
        if page.status != "approved":
            page.status = "extracted" if ep.needs_ai else "final"
        out.append(page)
    db.flush()
    return out


def handle_extract(db: Session, job: Job) -> None:
    doc = db.get(Document, job.document_id)
    if doc is None:
        return
    s = get_settings()
    doc.status = "processing"
    db.commit()
    if doc.kind in ("audio", "video"):
        jobs.enqueue(db, "transcribe", f"transcribe:{doc.id}", doc.id)
        return
    existing = {p.page_number: p for p in doc.pages}
    if existing and all(p.raw_source for p in existing.values()) and doc.kind not in ("spreadsheet",):
        pages = list(existing.values())  # already extracted (retry) - just (re)enqueue AI steps
    else:
        data = get_storage().get(doc.storage_key)
        try:
            res = extract(data, doc.kind, doc.mime_type, doc.filename)
        except UploadRejected as e:
            raise jobs.PermanentJobError(str(e))
        except Exception as e:  # parser crash on a malformed file is not transient
            raise jobs.PermanentJobError(f"Could not read this {doc.kind} file ({type(e).__name__})")
        doc.title = doc.title or res.title
        doc.occurred_at = doc.occurred_at or res.occurred_at
        doc.meta = {**(doc.meta or {}), **res.meta} or None
        if res.external_id and not doc.external_id:
            dup = db.scalar(select(Document.id).where(Document.owner_id == doc.owner_id,
                                                      Document.source_type == doc.source_type,
                                                      Document.external_id == res.external_id))
            if dup is None:
                doc.external_id = res.external_id
            else:
                doc.meta = {**(doc.meta or {}), "duplicate_of": dup}
        pages = _store_pages(db, doc, res.pages, existing)
        doc.page_count = len(pages)
        # spreadsheets -> queryable rows (idempotent: replace)
        db.execute(delete(Dataset).where(Dataset.document_id == doc.id))
        by_num = {p.page_number: p for p in pages}
        for sh in res.sheets:
            ds = Dataset(owner_id=doc.owner_id, document_id=doc.id, page_id=by_num[sh.page_number].id,
                         sheet_name=sh.sheet_name[:200], columns=sh.columns, row_count=len(sh.rows))
            db.add(ds)
            db.flush()
            db.add_all(DatasetRow(dataset_id=ds.id, row_number=i + 1, data=r) for i, r in enumerate(sh.rows))
        # attachments / mailbox messages -> child sources with their own pipeline
        known = {c.filename for c in db.scalars(select(Document).where(Document.parent_id == doc.id))}
        for child in res.children:
            if child.filename in known:
                continue
            r = sniff(child.data, child.filename)
            if r is None:
                continue
            kind, mime = r
            create_document(db, doc.owner_id, child.filename, kind, mime, child.data, parent_id=doc.id,
                            source_type=doc.source_type, occurred_at=child.occurred_at or doc.occurred_at,
                            commit=False)
        db.flush()
    if user_settings(db, doc.owner_id).ocr_engine == "tesseract":
        for p in pages:  # Tesseract only: OCR text is final, no Gemini vision correction
            if p.status in ("extracted", "ai_failed"):
                p.status, p.ai_error = "final", None
        return
    for p in pages:
        if p.status in ("extracted", "ai_failed") and p.page_number <= s.max_ai_pages_per_document:
            jobs.enqueue(db, "suggest", f"suggest:{p.id}", doc.id, p.id)
        elif p.status == "extracted":
            p.status, p.ai_error = "final", f"AI correction skipped: MAX_AI_PAGES_PER_DOCUMENT={s.max_ai_pages_per_document}"


def handle_transcribe(db: Session, job: Job) -> None:
    doc = db.get(Document, job.document_id)
    if doc is None or doc.pages:
        return  # deleted, or already transcribed (idempotent retry)
    check_budget(db, doc.owner_id, doc.id)
    ai = ai_for(db, doc.owner_id)
    data = get_storage().get(doc.storage_key)
    ctx = f"file '{doc.filename}'" + (f", recorded {doc.occurred_at.date().isoformat()}" if doc.occurred_at else "")
    db.commit()  # release the DB connection during the (long) AI call
    try:
        tr, usage = ai.transcribe(data, doc.mime_type, ctx)
    except AIError as e:
        if getattr(e, "usage", None):
            record_usage(db, doc.owner_id, doc.id, "transcription", ai.model_name, e.usage, False)
            db.commit()
        raise
    record_usage(db, doc.owner_id, doc.id, "transcription", usage.model, usage.as_dict())
    # group ~3-minute windows into passages, keeping timestamps for citation
    groups: list[list] = []
    for seg in sorted(tr.segments, key=lambda x: x.start_s):
        if not groups or seg.start_s - groups[-1][0].start_s >= 180:
            groups.append([])
        groups[-1].append(seg)
    pages = []
    for i, g in enumerate(groups, 1):
        start, end = g[0].start_s, max(x.end_s for x in g)
        body = "\n".join(f"[{_ts(x.start_s)}] {x.speaker}: {x.text.strip()}" for x in g)
        pages.append(Page(document_id=doc.id, page_number=i, label=f"{_ts(start)}–{_ts(end)}", start_s=start,
                          end_s=end, raw_text=body, raw_source="transcript", status="final", ai_model=usage.model))
    db.add_all(pages)
    doc.page_count = len(pages)
    doc.title = doc.title or tr.title[:500] or None
    doc.summary = tr.summary or None
    doc.meta = {**(doc.meta or {}), "duration_s": tr.duration_s, "language": tr.language,
                "speakers": sorted({x.speaker for x in tr.segments})}


def _ts(s: float) -> str:
    s = int(max(0, s))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


# ================================================================== OCR correction (scanned pages)
def handle_suggest(db: Session, job: Job) -> None:
    page = db.get(Page, job.page_id) if job.page_id else None
    if page is None:
        return
    if page.ai_text is not None and page.ai_error is None:
        return
    doc = page.document
    check_budget(db, doc.owner_id, doc.id)
    suggester = get_suggester()
    if page.status != "approved":
        page.status = "suggesting"
    db.commit()
    image = get_storage().get(page.image_key) if page.image_key else b""
    try:
        r = suggester.suggest(image, page.raw_text or "", page.raw_source or "unknown")
    except AIError as e:
        if getattr(e, "usage", None):
            record_usage(db, doc.owner_id, doc.id, "ocr_correction", suggester.model_name, e.usage, False)
            db.commit()
        raise
    if not r.is_demo:
        record_usage(db, doc.owner_id, doc.id, "ocr_correction", r.model,
                     dict(prompt_tokens=r.prompt_tokens, output_tokens=r.output_tokens,
                          total_tokens=r.total_tokens, latency_ms=r.latency_ms))
    page.ai_text, page.ai_summary, page.ai_tags = r.corrected_text, r.summary, r.tags
    page.ai_model, page.ai_is_demo, page.ai_error, page.ai_ms = r.model, r.is_demo, None, r.latency_ms
    if page.status != "approved":
        page.status = "suggested"


def on_suggest_retry(db: Session, job: Job, msg: str) -> None:
    page = db.get(Page, job.page_id) if job.page_id else None
    if page is not None:
        page.ai_error = f"{msg} - retrying (attempt {job.attempts}/{job.max_attempts})"
        if page.status != "approved":
            page.status = "suggesting"


def on_suggest_failed(db: Session, job: Job, msg: str) -> None:
    page = db.get(Page, job.page_id) if job.page_id else None
    if page is not None:
        page.ai_error = msg
        if page.status != "approved":
            page.status = "ai_failed"


def on_extract_failed(db: Session, job: Job, msg: str) -> None:
    doc = db.get(Document, job.document_id) if job.document_id else None
    if doc is not None:
        label = "Transcription" if job.kind == "transcribe" else "Extraction"
        doc.status, doc.error = "failed", f"{label} failed: {msg}"
        doc.knowledge_status = "skipped"


def retry_suggestion(db: Session, page: Page) -> None:
    job = db.scalar(select(Job).where(Job.idempotency_key == f"suggest:{page.id}"))
    page.ai_error = None
    page.ai_text = None
    if page.status != "approved":
        page.status = "extracted"
    if job is None:
        jobs.enqueue(db, "suggest", f"suggest:{page.id}", page.document_id, page.id)
    else:
        jobs.requeue(db, job)
    page.document.status = "processing"
    page.document.error = None


# ================================================================== status / orchestration
def refresh_document_status(document_id: Optional[str]) -> None:
    if not document_id:
        return
    db = SessionLocal()
    try:
        doc = db.get(Document, document_id)
        if doc is None:
            return
        active = db.scalar(select(func.count()).select_from(Job).where(
            Job.document_id == document_id, Job.kind.in_(TEXT_JOBS), Job.status.in_(("pending", "running"))))
        if doc.status != "failed":
            if active:
                doc.status = "processing"
            else:
                failed = sum(1 for p in doc.pages if p.status == "ai_failed")
                doc.status = "ready"
                doc.error = (f"AI correction failed on {failed} page(s); extracted text is still used."
                             if failed else None)
        if not active and doc.status == "ready":
            # Keyword search works as soon as the text exists: index now (no AI), instead of waiting for
            # the knowledge job, which may sit behind a backlog of slow local-model work.
            for p in doc.pages:
                index_page(db, p, doc.owner_id)
        if not active and doc.status == "ready" and doc.knowledge_status == "pending":
            if doc.pages:
                jobs.enqueue(db, "knowledge", f"knowledge:{doc.id}", doc.id)
                doc.knowledge_status = "processing"
            else:
                doc.knowledge_status = "skipped"  # e.g. a mailbox container
        db.commit()
    finally:
        db.close()


def reanalyse(db: Session, doc: Document) -> None:
    job = db.scalar(select(Job).where(Job.idempotency_key == f"knowledge:{doc.id}"))
    if job is None:
        jobs.enqueue(db, "knowledge", f"knowledge:{doc.id}", doc.id)
    else:
        jobs.requeue(db, job)
    doc.knowledge_status, doc.knowledge_error = "processing", None


# ================================================================== indexing
def index_page(db: Session, page: Page, owner_id: str) -> Optional[SearchEntry]:
    s = get_settings()
    entry = db.scalar(select(SearchEntry).where(SearchEntry.page_id == page.id))
    text_ = page.best_text.strip()
    allowed = page.approved_text is not None or s.index_unreviewed_text
    if not text_ or not allowed:
        if entry is not None:
            db.delete(entry)
        return None
    if entry is None:
        entry = SearchEntry(page_id=page.id, document_id=page.document_id, owner_id=owner_id, content=text_,
                            review_state=page.review_state)
        db.add(entry)
    elif entry.content != text_:
        entry.content, entry.embedding = text_, None
    entry.review_state = page.review_state
    return entry


def _passage_for_embedding(doc: Document, page: Page, text_: str) -> str:
    head = doc.title or doc.filename
    return f"{head}" + (f" — {page.label}" if page.label else "") + f"\n{text_}"


def embed_missing(db: Session, doc: Document, ai) -> None:
    entries = db.scalars(select(SearchEntry).where(
        SearchEntry.document_id == doc.id,
        or_(SearchEntry.embedding.is_(None), SearchEntry.embedding_model.is_distinct_from(ai.embed_model)))).all()
    if not entries:
        return
    pages = {p.id: p for p in doc.pages}
    texts = [_passage_for_embedding(doc, pages[e.page_id], e.content) for e in entries]
    db.commit()  # release the DB connection during the AI call
    vecs, usage = ai.embed(texts, "RETRIEVAL_DOCUMENT")
    for e, v in zip(entries, vecs):
        e.embedding, e.embedding_model = to_blob(v), ai.embed_model
    record_usage(db, doc.owner_id, doc.id, "embedding", usage.model, usage.as_dict())


def handle_embed_page(db: Session, job: Job) -> None:
    page = db.get(Page, job.page_id) if job.page_id else None
    if page is None:
        return
    doc = page.document
    index_page(db, page, doc.owner_id)
    db.flush()
    try:
        ai = ai_for(db, doc.owner_id)
    except AIError:
        return  # no AI: full-text search still works; nothing to retry
    embed_missing(db, doc, ai)


# ================================================================== knowledge extraction + discovery
def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s&.-]", "", name.lower())).strip()[:200]


def _date(v: str) -> Optional[date]:
    try:
        return date.fromisoformat(v[:10]) if v and re.match(r"\d{4}-\d{2}-\d{2}", v) else None
    except ValueError:
        return None


def source_context(doc: Document) -> str:
    parts = [f"kind={doc.kind}", f"title={doc.title or doc.filename}"]
    if doc.occurred_at:
        parts.append(f"date={doc.occurred_at.date().isoformat()}")
    m = doc.meta or {}
    for k in ("from", "to", "subject"):
        if m.get(k):
            parts.append(f"{k}={m[k]}")
    return "; ".join(parts)


def _batches(doc: Document, max_chars: int) -> list[tuple[str, dict[int, str]]]:
    out, cur, refs = [], [], {}
    size = 0
    for i, p in enumerate(doc.pages, 1):
        t = p.best_text.strip()
        if not t:
            continue
        block = f"[P{i}]" + (f" ({p.label})" if p.label else "") + f"\n{t}\n"
        if cur and size + len(block) > max_chars:
            out.append(("\n".join(cur), refs))
            cur, refs, size = [], {}, 0
        cur.append(block[:max_chars])
        refs[i] = p.id
        size += len(block)
    if cur:
        out.append(("\n".join(cur), refs))
    return out


def _get_entity(db: Session, cache: dict, owner_id: str, name: str, type_: str) -> Optional[Entity]:
    n = _norm(name)
    if not n:
        return None
    key = (type_, n)
    if key in cache:
        return cache[key]
    ent = db.scalar(select(Entity).where(Entity.owner_id == owner_id, Entity.type == type_, Entity.norm_name == n))
    if ent is None:
        ent = Entity(owner_id=owner_id, type=type_, name=name.strip()[:200], norm_name=n)
        try:
            with db.begin_nested():  # another worker may create the same entity concurrently
                db.add(ent)
                db.flush()
        except IntegrityError:
            ent = db.scalar(select(Entity).where(Entity.owner_id == owner_id, Entity.type == type_,
                                                 Entity.norm_name == n))
    cache[key] = ent
    return ent


def _terms(*texts: Optional[str]) -> set[str]:
    """Specific words of an item (crudely stemmed), used to pre-filter discovery candidates for local models."""
    out = set()
    for t in texts:
        for w in re.findall(r"[a-z0-9][a-z0-9.\-]*[a-z0-9]", (t or "").lower()):
            if len(w) >= 3 and w not in _GENERIC and not w.isdigit():
                out.add(w[:5] if len(w) > 5 else w)
    return out


def _relation_fits(relation: str, new_kind: str, old_kind: str) -> Optional[str]:
    """Return the relation to store, or None to drop the link."""
    if relation == "solves" and old_kind not in SOLVING_KINDS:
        return "similar"  # a non-solution can't solve anything; keep only the weaker claim
    if relation == "updates" and not (new_kind == old_kind or {new_kind, old_kind} <= {"decision", "action_item"}):
        return None
    return relation


def _item_text(it: KnowledgeItem) -> str:
    return " ".join(x for x in [f"{it.kind}: {it.title}", it.detail or "", f"Why: {it.rationale}" if it.rationale else ""] if x)


def handle_knowledge(db: Session, job: Job) -> None:
    doc = db.get(Document, job.document_id)
    if doc is None:
        return
    s = get_settings()
    # 1. full-text index (no AI needed)
    for p in doc.pages:
        index_page(db, p, doc.owner_id)
    doc.knowledge_error = None  # a new attempt is running; don't keep showing the previous attempt's error
    db.commit()
    # 2+. AI steps
    check_budget(db, doc.owner_id, doc.id)
    ai = ai_for(db, doc.owner_id)
    embed_missing(db, doc, ai)
    db.commit()

    # 3. knowledge extraction (idempotent: replace this source's items)
    db.execute(delete(KnowledgeItem).where(KnowledgeItem.document_id == doc.id))
    ctx = source_context(doc)
    new_items: list[KnowledgeItem] = []
    summaries: list[str] = []
    ent_cache: dict = {}
    for passages, refs in _batches(doc, s.knowledge_max_chars_per_call):
        check_budget(db, doc.owner_id, doc.id)
        db.commit()  # release the DB connection during the AI call (a retry starts by deleting partial items)
        try:
            out, usage = ai.extract_knowledge(passages, ctx)
        except AIError as e:
            if getattr(e, "usage", None):
                record_usage(db, doc.owner_id, doc.id, "knowledge", ai.model_name, e.usage, False)
                db.commit()
            raise
        record_usage(db, doc.owner_id, doc.id, "knowledge", usage.model, usage.as_dict())
        summaries.append(out.summary.strip())
        for k in out.items:
            item = KnowledgeItem(
                owner_id=doc.owner_id, document_id=doc.id, page_id=refs.get(k.passage) or next(iter(refs.values())),
                kind=k.kind, title=k.title.strip()[:300], detail=k.detail.strip() or None,
                rationale=k.rationale.strip() or None, evidence=k.evidence.strip()[:500] or None,
                occurred_on=_date(k.occurred_on) or (doc.occurred_at.date() if doc.occurred_at else None),
                status=k.status.strip()[:32] or None, owner_name=k.owner_name.strip()[:200] or None,
                due_on=_date(k.due_on))
            db.add(item)
            db.flush()
            seen = set()
            for e in k.entities:
                ent = _get_entity(db, ent_cache, doc.owner_id, e.name, e.type)
                if ent is not None and ent.id not in seen:
                    seen.add(ent.id)
                    db.add(ItemEntity(item_id=item.id, entity_id=ent.id, role=(e.role or None) and e.role[:32]))
            new_items.append(item)
    if not doc.summary:
        doc.summary = " ".join(summaries)[:4000] or None
    db.flush()

    # 4. embed items + discovery against OTHER sources' items
    if new_items:
        item_texts = [_item_text(i) for i in new_items]
        db.commit()
        vecs, usage = ai.embed(item_texts, "SEMANTIC_SIMILARITY")
        record_usage(db, doc.owner_id, doc.id, "embedding", usage.model, usage.as_dict())
        for it, v in zip(new_items, vecs):
            it.embedding, it.embedding_model = to_blob(v), ai.embed_model
        db.commit()
        discover(db, doc, new_items, vecs, ai)
    doc.knowledge_status, doc.knowledge_error = "done", None


def discover(db: Session, doc: Document, new_items: list[KnowledgeItem], vecs, ai) -> int:
    """Link new knowledge to older knowledge in other sources; surface noteworthy links."""
    s = get_settings()
    family = {doc.id} | ({doc.parent_id} if doc.parent_id else set())
    old = db.execute(select(KnowledgeItem.id, KnowledgeItem.embedding, KnowledgeItem.document_id,
                            KnowledgeItem.title, KnowledgeItem.detail).where(
        KnowledgeItem.owner_id == doc.owner_id, KnowledgeItem.document_id.notin_(family),
        KnowledgeItem.kind.in_(DISCOVERY_KINDS),  # plain facts/events are poor discovery targets
        KnowledgeItem.embedding.is_not(None), KnowledgeItem.embedding_model == ai.embed_model)).all()
    old = [o for o in old if db.get(Document, o.document_id).parent_id != doc.id]
    if not old:
        return 0
    M = np.stack([from_blob(o.embedding) for o in old])
    # Local models judge loosely: only ask about pairs that share at least one specific word.
    lexical = getattr(ai, "engine", "") == "haystack"
    old_terms = [_terms(o.title, o.detail) for o in old] if lexical else []
    pairs: list[tuple[KnowledgeItem, str, float]] = []
    for it, v in zip(new_items, vecs):
        if it.kind not in DISCOVERY_KINDS:
            continue
        sims = M @ v
        terms = _terms(it.title, it.detail) if lexical else set()
        for j in np.argsort(-sims)[: s.discovery_max_candidates]:
            if sims[j] >= s.discovery_min_similarity and (not lexical or terms & old_terms[j]):
                pairs.append((it, old[j].id, float(sims[j])))
    pairs = sorted(pairs, key=lambda p: -p[2])[:25]
    if not pairs:
        return 0
    lines = []
    for n, (it, oid, sim) in enumerate(pairs, 1):
        o = db.get(KnowledgeItem, oid)
        od = db.get(Document, o.document_id)
        lines.append(f"Pair {n}\nNEWER ({source_context(doc)}): {_item_text(it)}\n"
                     f"OLDER ({source_context(od)}; date={o.occurred_on or 'unknown'}): {_item_text(o)}\n")
    check_budget(db, doc.owner_id, doc.id)
    db.commit()
    out, usage = ai.judge_links("\n".join(lines))
    record_usage(db, doc.owner_id, doc.id, "discovery", usage.model, usage.as_dict())
    n_disc = 0
    for j in out.judgements:
        # same_subject is checked in code: small local models often pick a relation for pairs they
        # themselves describe as different topics.
        if not 1 <= j.pair <= len(pairs) or j.relation == "unrelated" or not j.same_subject:
            continue
        it, oid, sim = pairs[j.pair - 1]
        relation = _relation_fits(j.relation, it.kind, db.get(KnowledgeItem, oid).kind)
        if relation is None:
            continue
        if db.scalar(select(ItemLink.id).where(or_(  # concurrent jobs may judge the same pair from both sides
                (ItemLink.src_item_id == it.id) & (ItemLink.dst_item_id == oid),
                (ItemLink.src_item_id == oid) & (ItemLink.dst_item_id == it.id)))):
            continue
        link = ItemLink(owner_id=doc.owner_id, src_item_id=it.id, dst_item_id=oid, relation=relation,
                        explanation=j.explanation.strip(), score=round(sim, 4))
        db.add(link)
        db.flush()
        # A fix found elsewhere for a new problem, or a conflict, is always worth surfacing.
        if j.noteworthy or relation in ("solves", "contradicts"):
            db.add(Discovery(owner_id=doc.owner_id, link_id=link.id, trigger_document_id=doc.id,
                             headline=j.headline.strip()[:300], explanation=j.explanation.strip()))
            n_disc += 1
        if relation == "updates":
            old_item = db.get(KnowledgeItem, oid)
            if old_item.kind == "decision" and (old_item.status or "") != "superseded":
                old_item.status = "superseded"
    log.info("source %s: %d links judged, %d discoveries", doc.id, len(out.judgements), n_disc)
    return n_disc


def on_knowledge_failed(db: Session, job: Job, msg: str) -> None:
    doc = db.get(Document, job.document_id) if job.document_id else None
    if doc is not None:
        doc.knowledge_status, doc.knowledge_error = "failed", msg


def on_knowledge_retry(db: Session, job: Job, msg: str) -> None:
    doc = db.get(Document, job.document_id) if job.document_id else None
    if doc is not None:
        doc.knowledge_error = f"{msg} - retrying (attempt {job.attempts}/{job.max_attempts})"


def register_handlers() -> None:
    from . import agent, gmail

    jobs.HANDLERS.update({"answer": agent.handle_answer, "extract": handle_extract, "suggest": handle_suggest, "transcribe": handle_transcribe,
                          "knowledge": handle_knowledge, "embed_page": handle_embed_page,
                          "gmail_sync": gmail.handle_sync})
    jobs.ON_RETRY.update({"suggest": on_suggest_retry, "knowledge": on_knowledge_retry,
                          "answer": agent.on_answer_retry})
    jobs.ON_PERMANENT_FAILURE.update({"suggest": on_suggest_failed, "extract": on_extract_failed,
                                      "transcribe": on_extract_failed, "knowledge": on_knowledge_failed,
                                      "answer": agent.on_answer_failed})
    if refresh_document_status not in jobs.AFTER_JOB:
        jobs.AFTER_JOB.append(refresh_document_status)


# ================================================================== approval
def approve_page(db: Session, page: Page, user: User, approved_text: str) -> None:
    page.approved_text = approved_text
    page.approved_at = utcnow()
    page.approved_by = user.id
    page.status = "approved"
    index_page(db, page, user.id)
    jobs.enqueue(db, "embed_page", f"embed_page:{page.id}:{utcnow().timestamp()}", page.document_id, page.id)


def unapprove_page(db: Session, page: Page) -> None:
    page.approved_text = page.approved_at = page.approved_by = None
    page.status = ("suggested" if page.ai_text is not None else
                   "ai_failed" if page.ai_error and page.raw_source in ("ocr", "ocr_unavailable", "pdf_text") else
                   "final" if page.raw_source not in ("ocr", "ocr_unavailable") else "extracted")
    entry = index_page(db, page, page.document.owner_id)
    if entry is not None:
        jobs.enqueue(db, "embed_page", f"embed_page:{page.id}:{utcnow().timestamp()}", page.document_id, page.id)


# ================================================================== search
def search(db: Session, owner_id: str, q: str, limit: int = 10) -> list[dict]:
    """PostgreSQL full-text search (websearch syntax) over indexed passages."""
    q = (q or "").strip()[:300]
    if not q:
        return []
    limit = max(1, min(limit, 50))
    sql = text(f"""
        SELECT se.page_id, se.document_id, COALESCE(d.title, d.filename) AS title, d.filename, d.kind,
               p.page_number, p.label, se.review_state, d.occurred_at,
               ts_rank_cd(se.tsv, query) AS score,
               ts_headline('english', se.content, query,
                 'StartSel={HL_START}, StopSel={HL_END}, MaxFragments=2, MaxWords=30, MinWords=10') AS snippet
        FROM search_entries se
        JOIN pages p ON p.id = se.page_id
        JOIN documents d ON d.id = se.document_id,
             websearch_to_tsquery('english', :q) query
        WHERE se.owner_id = :o AND se.tsv @@ query
        ORDER BY score DESC, p.page_number ASC
        LIMIT :n""")
    rows = db.execute(sql, {"q": q, "o": owner_id, "n": limit}).mappings().all()
    return [dict(r) | {"score": float(r["score"])} for r in rows]


def semantic_search(db: Session, owner_id: str, q: str, limit: int = 10, ai=None) -> list[dict]:
    ai = ai or ai_for(db, owner_id)
    rows = db.execute(select(SearchEntry.page_id, SearchEntry.embedding).where(
        SearchEntry.owner_id == owner_id, SearchEntry.embedding.is_not(None),
        SearchEntry.embedding_model == ai.embed_model)).all()
    if not rows:
        return []
    (qv,), usage = ai.embed([q], "RETRIEVAL_QUERY")
    M = np.stack([from_blob(r.embedding) for r in rows])
    sims = M @ qv
    top = np.argsort(-sims)[:limit]
    return [{"page_id": rows[i].page_id, "score": float(sims[i])} for i in top]


def hybrid_search(db: Session, owner_id: str, q: str, limit: int = 8, ai=None) -> list[dict]:
    """Reciprocal-rank fusion of full-text and embedding results; returns passage records."""
    fts = search(db, owner_id, q, limit * 2)
    try:
        sem = semantic_search(db, owner_id, q, limit * 2, ai)
    except AIError:
        sem = []
    score: dict[str, float] = {}
    for rank, r in enumerate(fts):
        score[r["page_id"]] = score.get(r["page_id"], 0) + 1 / (60 + rank)
    for rank, r in enumerate(sem):
        score[r["page_id"]] = score.get(r["page_id"], 0) + 1 / (60 + rank)
    snippets = {r["page_id"]: r["snippet"] for r in fts}
    out = []
    for pid in sorted(score, key=lambda k: -score[k])[:limit]:
        p = db.get(Page, pid)
        d = p.document
        txt = p.best_text
        out.append({"page_id": pid, "document_id": d.id, "title": d.title or d.filename, "kind": d.kind,
                    "label": p.label, "page_number": p.page_number, "review_state": p.review_state,
                    "date": d.occurred_at.date().isoformat() if d.occurred_at else None,
                    "snippet": snippets.get(pid) or txt[:400], "text": txt[:1500]})
    return out


# ================================================================== deletion
def _descendants(db: Session, doc_id: str) -> list[str]:
    ids, frontier = [], [doc_id]
    while frontier:
        kids = db.scalars(select(Document.id).where(Document.parent_id.in_(frontier))).all()
        ids += kids
        frontier = kids
    return ids


def delete_document(db: Session, doc: Document) -> dict:
    """Cascade: source files -> page images -> passages/text -> search index, knowledge, datasets,
    links, discoveries, jobs; also child sources (attachments, mailbox messages).
    Blobs go first so a crash can never leave readable files for a deleted source.
    LLM usage rows keep token counts (no content) with document_id set NULL."""
    ids = [doc.id] + _descendants(db, doc.id)
    blobs = 0
    for d_id in ids:
        d = db.get(Document, d_id)
        blobs += get_storage().delete_prefix(doc_prefix(d.owner_id, d.id))
    pages = db.scalar(select(func.count()).select_from(Page).where(Page.document_id.in_(ids)))
    entries = db.scalar(select(func.count()).select_from(SearchEntry).where(SearchEntry.document_id.in_(ids)))
    items = db.scalar(select(func.count()).select_from(KnowledgeItem).where(KnowledgeItem.document_id.in_(ids)))
    db.execute(text("UPDATE llm_usage SET document_id = NULL WHERE document_id = ANY(:ids)"), {"ids": ids})
    db.delete(doc)
    db.commit()
    log.info("source %s deleted (sources=%d blobs=%d pages=%d index=%d items=%d)", doc.id, len(ids), blobs, pages,
             entries, items)
    return {"sources_deleted": len(ids), "blobs_deleted": blobs, "pages_deleted": int(pages or 0),
            "search_entries_deleted": int(entries or 0), "knowledge_items_deleted": int(items or 0)}
