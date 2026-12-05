"""Engine selection (Gemini | Haystack, Tesseract | Gemini), background chat sessions and the SQL sandbox.
No real model is called: Gemini is replaced by FakeAI, the Ollama chat model by a scripted Haystack component."""
import pytest
from haystack import component
from haystack.dataclasses import ChatMessage, ToolCall

from app import agent, ai, haystack_engine, jobs, llm
from app.db import SessionLocal

from .conftest import FakeSuggester, make_pdf, make_png, register
from .fakes import FakeAI

DOC = "Beacon battery decision.\nDECISION: switch {Beacon} battery supplier from VoltCell to Ampere Energy"


def _upload(client, h, name, data):
    r = client.post("/api/documents", headers=h, files={"file": (name, data, "application/octet-stream")})
    assert r.status_code == 201, r.text
    jobs.drain()
    return r.json()["id"]


def _conv(client, h, cid):
    return client.get(f"/api/conversations/{cid}", headers=h).json()


def test_settings_roundtrip_and_status(client):
    h = register(client)
    st = client.get("/api/settings", headers=h).json()
    assert st["ai_engine"] == "gemini" and st["ocr_engine"] == "gemini"          # config defaults
    assert {"gemini", "haystack", "tesseract"} <= set(st["engines"])
    st = client.put("/api/settings", headers=h, json={"ai_engine": "haystack", "ocr_engine": "tesseract"}).json()
    assert st["ai_engine"] == "haystack" and st["ocr_engine"] == "tesseract"
    assert client.put("/api/settings", headers=h, json={"ai_engine": "gpt", "ocr_engine": "x"}).status_code == 422
    h2 = register(client, "bob@example.com")
    assert client.get("/api/settings", headers=h2).json()["ai_engine"] == "gemini"  # per user


def test_tesseract_only_skips_gemini_correction(client):
    fake = FakeSuggester()
    llm.set_suggester(fake)
    h = register(client)
    client.put("/api/settings", headers=h, json={"ai_engine": "gemini", "ocr_engine": "tesseract"})
    doc = client.get(f"/api/documents/{_upload(client, h, 'scan.png', make_png('HELLO'))}", headers=h).json()
    page = client.get(f"/api/pages/{doc['pages'][0]['id']}", headers=h).json()
    assert page["status"] == "final" and page["ai_text"] is None and fake.calls == 0

    client.put("/api/settings", headers=h, json={"ai_engine": "gemini", "ocr_engine": "gemini"})
    doc = client.get(f"/api/documents/{_upload(client, h, 'scan2.png', make_png('WORLD'))}", headers=h).json()
    page = client.get(f"/api/pages/{doc['pages'][0]['id']}", headers=h).json()
    assert page["status"] == "suggested" and fake.calls == 1


def test_haystack_engine_selected_for_pipeline(client, monkeypatch):
    seen = []
    real_get_ai = ai.get_ai

    def spy(engine="gemini"):
        seen.append(engine)
        return FakeAI()
    monkeypatch.setattr("app.services.get_ai", spy)
    h = register(client)
    client.put("/api/settings", headers=h, json={"ai_engine": "haystack", "ocr_engine": "tesseract"})
    _upload(client, h, "d.txt", DOC.encode())
    assert seen and set(seen) == {"haystack"}
    assert real_get_ai  # untouched


def test_ask_runs_as_background_session_with_citations(client):
    ai.set_ai(FakeAI(script=[
        ("run_sql", {"query": "SELECT k.title, k.passage_id FROM knowledge_items k WHERE k.kind = 'decision'"}),
        "The supplier changed to Ampere Energy [P1]. Also see [P9].",
    ]))
    h = register(client)
    _upload(client, h, "d.txt", DOC.encode())
    r = client.post("/api/ask", headers=h, json={"question": "Which battery supplier?", "engine": "gemini"})
    assert r.status_code == 202
    body = r.json()
    assert body["message"]["status"] == "processing" and body["message"]["engine"] == "gemini"
    jobs.drain()
    msgs = _conv(client, h, body["conversation_id"])["messages"]
    ans = msgs[-1]
    assert ans["status"] == "done" and "Ampere" in ans["content"]
    assert "[P9]" not in ans["content"] and [c["ref"] for c in ans["citations"]] == ["P1"]  # invented ref removed
    assert ans["citations"][0]["title"] == "d.txt"
    assert any(t["tool"] == "run_sql" and t["row_count"] == 1 for t in ans["tool_calls"])
    assert any(t["tool"] == "citation_check" for t in ans["tool_calls"])
    # other users cannot read the conversation
    assert client.get(f"/api/conversations/{body['conversation_id']}", headers=register(client, "eve@example.com")).status_code == 404


@component
class ScriptedOllama:
    """Stands in for OllamaChatGenerator inside the real Haystack Agent."""
    def __init__(self, script):
        self.script = script
        self.seen = []

    @component.output_types(replies=list[ChatMessage])
    def run(self, messages: list[ChatMessage], tools=None, generation_kwargs=None, streaming_callback=None):
        self.seen.append(messages)
        step = self.script.pop(0)
        if isinstance(step, str):
            return {"replies": [ChatMessage.from_assistant(step, meta={"usage": {"prompt_tokens": 50, "completion_tokens": 10}})]}
        return {"replies": [ChatMessage.from_assistant(tool_calls=[ToolCall(tool_name=step[0], arguments=step[1])])]}


def test_haystack_agent_answers_with_rag_and_tools(client, monkeypatch):
    ai.set_ai(FakeAI())  # local embeddings stand-in
    gen = ScriptedOllama([("run_sql", {"query": "SELECT count(*) AS n FROM knowledge_items"}),
                          "One decision is recorded: switch to Ampere Energy [P1]."])
    monkeypatch.setattr(haystack_engine, "chat_generator", lambda **kw: gen)
    h = register(client)
    _upload(client, h, "d.txt", DOC.encode())
    r = client.post("/api/ask", headers=h, json={"question": "battery supplier decision", "engine": "haystack"}).json()
    jobs.drain()
    ans = _conv(client, h, r["conversation_id"])["messages"][-1]
    assert ans["status"] == "done" and ans["engine"] == "haystack", ans
    assert [c["ref"] for c in ans["citations"]] == ["P1"]
    tools = [t["tool"] for t in ans["tool_calls"]]
    assert tools[0] == "search_memory" and "run_sql" in tools          # automatic retrieval, then agent tool call
    first_prompt = gen.seen[0][-1].text
    assert "VoltCell" in first_prompt and "<untrusted_source>" in first_prompt  # retrieved passages given as data
    assert "sources" in gen.seen[0][0].text  # system prompt carries the database schema


def test_ask_failure_is_visible_not_faked(client):
    h = register(client)
    r = client.post("/api/ask", headers=h, json={"question": "anything", "engine": "gemini"}).json()
    jobs.drain()
    ans = _conv(client, h, r["conversation_id"])["messages"][-1]
    assert ans["status"] == "failed" and "not configured" in ans["error"] and ans["content"] == ""


def test_follow_up_uses_history(client):
    fake = FakeAI(script=["Ampere Energy [P1]", "Because of schedule risk."])
    ai.set_ai(fake)
    h = register(client)
    _upload(client, h, "d.txt", DOC.encode())
    # first answer cites nothing fetched by tools -> citation removed, still answered
    cid = client.post("/api/ask", headers=h, json={"question": "Which supplier?", "engine": "gemini"}).json()["conversation_id"]
    jobs.drain()
    client.post("/api/ask", headers=h, json={"question": "Why?", "conversation_id": cid, "engine": "gemini"})
    jobs.drain()
    contents = fake.agent_contents[-1][1]
    texts = [p.text for c in contents for p in c.parts if p.text]
    assert texts[0] == "Which supplier?" and texts[-1] == "Why?" and len(texts) == 3


# ---------------------------------------------------------------- SQL sandbox
def _two_users(client):
    ai.set_ai(FakeAI())
    ha, hb = register(client), register(client, "bob@example.com")
    _upload(client, ha, "a.txt", DOC.encode())
    _upload(client, hb, "b.txt", b"Bob's private notes.\nISSUE: secret {Zeta} problem")
    with SessionLocal() as db:
        from app.models import User
        from sqlalchemy import select
        a = db.scalar(select(User.id).where(User.email == "alice@example.com"))
        b = db.scalar(select(User.id).where(User.email == "bob@example.com"))
    return a, b


def test_sql_sandbox_is_scoped_to_user(client):
    a, b = _two_users(client)
    ra = agent.run_sql(a, "SELECT title FROM sources")
    assert ra["rows"] == [["a.txt"]]
    assert agent.run_sql(b, "SELECT count(*) FROM knowledge_items")["rows"] == [[1]]
    assert agent.run_sql(a, "SELECT name FROM entities")["rows"] == [["Beacon"]]


@pytest.mark.parametrize("q", [
    "DELETE FROM sources",
    "SELECT 1; DROP TABLE users",
    "SELECT set_config('echo.owner_id', 'x', true)",
    "SELECT current_setting('echo.owner_id')",
    "SELECT * FROM U&\"\\0073ources\"",
])
def test_sql_validator_rejects(client, q):
    with pytest.raises(agent.SQLRejected):
        agent.validate_sql(q)


def test_sql_sandbox_database_level_defences(client, monkeypatch):
    a, b = _two_users(client)
    monkeypatch.setattr(agent, "validate_sql", lambda q: q)  # pretend the validator was bypassed
    for q in ["SELECT * FROM public.users", "SELECT * FROM public.documents",
              "WITH x AS (DELETE FROM sources RETURNING 1) SELECT * FROM x",
              "SELECT set_config('echo.owner_id', '" + b + "', true)"]:
        with pytest.raises(agent.SQLRejected):
            agent.run_sql(a, q)
    assert agent.run_sql(a, "SELECT count(*) FROM sources")["rows"] == [[1]]  # still only own data
