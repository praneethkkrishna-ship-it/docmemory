"""End-to-end API flows on PostgreSQL with explicit fakes for Gemini."""
from email.message import EmailMessage
from pathlib import Path

from sqlalchemy import func, select

from app import ai, jobs, llm
from app.config import get_settings
from app.db import SessionLocal
from app.models import Document, Entity, ItemLink, Job, KnowledgeItem, LLMUsage, Page, SearchEntry

from .conftest import FakeSuggester, make_pdf, make_png, register
from .fakes import FakeAI

PAGE1 = ("Incident report.\nISSUE: {Atlas} robots lose wifi connection when roaming between access points\n"
         "SOLUTION: enable fast roaming 802.11r on access points and set robot roaming threshold for wifi connection")
PAGE2 = "Second page: warranty terms for the replacement pump, valid for 24 months. Teh end."
BEACON = ("Beacon test hall report.\nISSUE: drones lose wifi connection when roaming between access points "
          "in {Beacon} test hall")


def _wait(client, headers, doc_id):
    jobs.drain()
    return client.get(f"/api/documents/{doc_id}", headers=headers).json()


def _upload(client, h, name, data, ctype="application/octet-stream"):
    r = client.post("/api/documents", headers=h, files={"file": (name, data, ctype)})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_pdf_flow_knowledge_search_approve_delete(client):
    fake = FakeAI()
    ai.set_ai(fake)
    h = register(client)
    doc_id = _upload(client, h, "atlas incident.pdf", make_pdf([PAGE1, PAGE2]))

    doc = _wait(client, h, doc_id)
    assert doc["status"] == "ready" and doc["knowledge_status"] == "done", doc
    assert doc["page_count"] == 2 and doc["kind"] == "pdf"
    p2 = client.get(f"/api/pages/{doc['pages'][1]['id']}", headers=h).json()
    assert p2["raw_source"] == "pdf_text" and p2["status"] == "final"    # digital text: no AI correction step
    assert "Teh end" in p2["raw_text"] and p2["ai_text"] is None and p2["approved_text"] is None

    # knowledge extracted with passage + entity links
    items = client.get(f"/api/documents/{doc_id}/knowledge", headers=h).json()
    assert {i["kind"] for i in items} == {"issue", "solution"}
    assert all(i["page_number"] == 1 for i in items)
    assert any(e["name"] == "Atlas" for i in items for e in i["entities"])

    # indexed before review, marked as unreviewed
    s = client.post("/api/search", headers=h, json={"q": "warranty pump"}).json()
    assert len(s["results"]) == 1 and s["results"][0]["review_state"] == "extracted"
    assert s["results"][0]["page_number"] == 2 and "⟪" in s["results"][0]["snippet"]

    # human edits and approves -> index updated
    r = client.post(f"/api/pages/{p2['id']}/approve", headers=h, json={"text": p2["raw_text"].replace("Teh", "The") + " Paid by transfer."})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    jobs.drain()
    hit = client.post("/api/search", headers=h, json={"q": "transfer"}).json()["results"]
    assert hit and hit[0]["review_state"] == "approved"
    hy = client.post("/api/search", headers=h, json={"q": "roaming wifi", "mode": "hybrid"}).json()
    assert hy["results"][0]["page_number"] == 1

    # user scoping
    h2 = register(client, "bob@example.com")
    assert client.get(f"/api/documents/{doc_id}", headers=h2).status_code == 404
    assert client.get(f"/api/pages/{p2['id']}", headers=h2).status_code == 404
    assert client.get(f"/api/documents/{doc_id}/knowledge", headers=h2).status_code == 404
    assert client.get("/api/knowledge", headers=h2).json() == []
    assert client.post("/api/search", headers=h2, json={"q": "warranty"}).json()["results"] == []

    # cascade delete
    storage_root = Path(get_settings().local_storage_dir)
    r = client.delete(f"/api/documents/{doc_id}", headers=h)
    assert r.status_code == 200
    assert r.json()["pages_deleted"] == 2 and r.json()["knowledge_items_deleted"] == 2
    assert not any(f for f in storage_root.rglob("*") if f.is_file())
    with SessionLocal() as db:
        for model in (Page, SearchEntry, Job, KnowledgeItem):
            assert db.scalar(select(func.count()).select_from(model)) == 0
        assert db.scalar(select(func.count()).select_from(LLMUsage)) > 0  # spend history kept, no content
    assert client.post("/api/search", headers=h, json={"q": "warranty"}).json()["results"] == []


def test_forgotten_knowledge_discovery(client):
    ai.set_ai(FakeAI())
    h = register(client)
    _wait(client, h, _upload(client, h, "atlas.pdf", make_pdf([PAGE1])))
    beacon = _upload(client, h, "beacon.txt", BEACON.encode())
    _wait(client, h, beacon)
    disc = client.get("/api/discoveries", headers=h).json()
    assert len(disc) >= 1
    assert all(x["new_item"]["document_id"] == beacon and x["past_item"]["source_title"] == "atlas.pdf" for x in disc)
    # the fake model says "solves" for every pair; that relation is kept only when the older item is a solution
    for x in disc:
        assert x["relation"] == ("solves" if x["past_item"]["kind"] in ("solution", "lesson", "decision") else "similar")
        assert x["explanation"]
    d = disc[0]
    assert client.post(f"/api/discoveries/{d['id']}/dismiss", headers=h).status_code == 200
    assert len(client.get("/api/discoveries", headers=h).json()) == len(disc) - 1
    a = client.get("/api/analytics", headers=h).json()
    assert a["items_by_kind"]["issue"] == 2


def test_links_between_different_subjects_are_discarded(client):
    fake = FakeAI()
    fake.same_subject = False  # the model says "solves" but also that the items are about different things
    ai.set_ai(fake)
    h = register(client)
    _wait(client, h, _upload(client, h, "atlas.pdf", make_pdf([PAGE1])))
    _wait(client, h, _upload(client, h, "beacon.txt", BEACON.encode()))
    assert fake.calls.get("judge")
    assert client.get("/api/discoveries", headers=h).json() == []
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(ItemLink)) == 0


def test_no_gemini_keyword_search_still_works_and_knowledge_fails_visibly(client):
    h = register(client)
    doc = _wait(client, h, _upload(client, h, "a.pdf", make_pdf([PAGE2])))
    assert doc["status"] == "ready"
    assert doc["knowledge_status"] == "failed" and "not configured" in doc["knowledge_error"]
    assert client.post("/api/search", headers=h, json={"q": "warranty"}).json()["results"]
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(KnowledgeItem)) == 0  # nothing fabricated
    r = client.post("/api/ask", headers=h, json={"question": "What is the warranty?"}).json()
    jobs.drain()
    m = client.get(f"/api/conversations/{r['conversation_id']}", headers=h).json()["messages"][-1]
    assert m["status"] == "failed" and "not configured" in m["error"] and m["content"] == ""


def test_image_ocr_correction_flow_and_demo_label(client, monkeypatch):
    llm.set_suggester(FakeSuggester())
    ai.set_ai(FakeAI())
    h = register(client)
    doc = _wait(client, h, _upload(client, h, "scan.png", make_png("HELLO")))
    page = client.get(f"/api/pages/{doc['pages'][0]['id']}", headers=h).json()
    assert page["raw_source"] in ("ocr", "ocr_unavailable") and page["status"] == "suggested" and page["has_image"]

    monkeypatch.setenv("DEMO_MODE", "true")
    get_settings.cache_clear()
    llm.set_suggester(None)
    ai.set_ai(None)
    assert client.get("/api/health").json()["ai_mode"] == "demo"
    doc = _wait(client, h, _upload(client, h, "scan2.png", make_png("WORLD")))
    page = client.get(f"/api/pages/{doc['pages'][0]['id']}", headers=h).json()
    assert page["ai_is_demo"] is True and page["ai_summary"].startswith("[DEMO MODE]")
    assert doc["knowledge_status"] == "failed" and "DEMO_MODE" in doc["knowledge_error"]


def test_transient_ai_error_retries_then_succeeds(client):
    fake = FakeSuggester(fail_times=2, retryable=True)
    llm.set_suggester(fake)
    h = register(client)
    doc = _wait(client, h, _upload(client, h, "a.png", make_png("x")))
    page = client.get(f"/api/pages/{doc['pages'][0]['id']}", headers=h).json()
    assert fake.calls == 3 and page["status"] == "suggested" and page["ai_error"] is None


def test_retry_endpoint_after_permanent_failure(client):
    h = register(client)
    doc = _wait(client, h, _upload(client, h, "a.png", make_png("x")))
    pid = doc["pages"][0]["id"]
    assert client.get(f"/api/pages/{pid}", headers=h).json()["status"] == "ai_failed"
    llm.set_suggester(FakeSuggester())
    assert client.post(f"/api/pages/{pid}/retry-ai", headers=h).status_code == 200
    jobs.drain()
    assert client.get(f"/api/pages/{pid}", headers=h).json()["status"] == "suggested"


def test_token_budget_per_document(client, monkeypatch):
    monkeypatch.setenv("MAX_TOKENS_PER_DOCUMENT", "150")
    get_settings.cache_clear()
    llm.set_suggester(FakeSuggester(tokens=100))
    h = register(client)
    doc = _wait(client, h, _upload(client, h, "scan.pdf", make_pdf(["", "", ""])))  # blank pages -> OCR + AI
    statuses = [p["status"] for p in doc["pages"]]
    assert statuses.count("suggested") == 2 and statuses.count("ai_failed") == 1
    assert "budget" in next(p for p in doc["pages"] if p["status"] == "ai_failed")["ai_error"].lower()


def test_upload_validation(client):
    h = register(client)
    assert client.post("/api/documents", headers=h, files={"file": ("x.exe", b"MZ\x90\x00", "application/x-msdownload")}).status_code == 422
    assert client.post("/api/documents", headers=h, files={"file": ("fake.pdf", b"not a pdf", "application/pdf")}).status_code == 422
    assert client.post("/api/documents", headers=h, files={"file": ("bad.pdf", b"%PDF-1.4 garbage", "application/pdf")}).status_code == 422
    assert client.post("/api/documents", headers=h, files={"file": ("x.eml", b"just text, no headers", "message/rfc822")}).status_code == 422
    assert client.post("/api/documents", files={"file": ("a.png", make_png("x"), "image/png")}).status_code == 401


def test_page_limit(client, monkeypatch):
    monkeypatch.setenv("MAX_PAGES_PER_DOCUMENT", "2")
    get_settings.cache_clear()
    h = register(client)
    r = client.post("/api/documents", headers=h, files={"file": ("big.pdf", make_pdf(["a" * 40] * 3), "application/pdf")})
    assert r.status_code == 422 and "limit is 2" in r.json()["detail"]


def _email_with_attachment() -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "Mei <mei@example.com>", "team@example.com", "Wi-Fi drops"
    m["Date"], m["Message-ID"] = "Mon, 02 Mar 2026 09:40:00 +0000", "<abc123@example.com>"
    m.set_content("Drones lose connection in the test hall.\nISSUE: wifi drops in {Beacon}")
    m.add_attachment(b"Project,Amount\nBeacon,100\nAtlas,50\n", maintype="text", subtype="csv", filename="costs.csv")
    return bytes(m)


def test_email_with_attachment_and_spreadsheet_rows(client):
    ai.set_ai(FakeAI())
    h = register(client)
    eid = _upload(client, h, "mail.eml", _email_with_attachment())
    jobs.drain()
    doc = client.get(f"/api/documents/{eid}", headers=h).json()
    assert doc["kind"] == "email" and doc["email"]["subject"] == "Wi-Fi drops" and doc["occurred_at"].startswith("2026-03-02")
    assert len(doc["children_list"]) == 1
    child = client.get(f"/api/documents/{doc['children_list'][0]['id']}", headers=h).json()
    assert child["kind"] == "spreadsheet" and child["datasets"][0]["row_count"] == 2
    rows = client.get(f"/api/datasets/{child['datasets'][0]['id']}/rows", headers=h).json()
    assert rows["rows"][0] == {"Project": "Beacon", "Amount": 100}
    assert len(client.get("/api/documents", headers=h).json()) == 1  # attachments listed under the email
    # same Message-ID again -> marked as duplicate, not re-linked
    dup = _upload(client, h, "mail-copy.eml", _email_with_attachment())
    jobs.drain()
    assert client.get(f"/api/documents/{dup}", headers=h).json()["meta"]["duplicate_of"] == eid
    # deleting the email deletes its attachment
    r = client.delete(f"/api/documents/{eid}", headers=h).json()
    assert r["sources_deleted"] == 2
    assert client.get(f"/api/documents/{child['id']}", headers=h).status_code == 404


def test_mailbox_split_into_messages(client):
    h = register(client)
    msgs = []
    for i in range(3):
        m = EmailMessage()
        m["From"], m["Subject"], m["Date"] = "a@example.com", f"Update {i}", f"Fri, 1{i} Feb 2026 10:00:00 +0000"
        m.set_content(f"Weekly update number {i}")
        msgs.append(b"From MAILER-DAEMON Thu Jan  1 00:00:00 2026\n" + bytes(m) + b"\n")
    mid = _upload(client, h, "box.mbox", b"".join(msgs))
    jobs.drain()
    doc = client.get(f"/api/documents/{mid}", headers=h).json()
    assert doc["kind"] == "mailbox" and len(doc["children_list"]) == 3 and doc["knowledge_status"] == "skipped"
    assert {c["title"] for c in doc["children_list"]} == {"Update 0", "Update 1", "Update 2"}


def test_meeting_recording_transcribed_with_timestamps(client):
    import io, wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\x00\x00" * 8000)
    ai.set_ai(FakeAI())
    h = register(client)
    doc = _wait(client, h, _upload(client, h, "meeting.wav", buf.getvalue()))
    assert doc["kind"] == "audio" and doc["status"] == "ready" and doc["duration_s"] == 300.0
    assert [p["label"] for p in doc["pages"]] == ["00:00:00–00:03:10", "00:03:20–00:04:50"]
    page = client.get(f"/api/pages/{doc['pages'][0]['id']}", headers=h).json()
    assert page["raw_source"] == "transcript" and "[00:00:00] Arjun:" in page["raw_text"]


def test_stop_waiting_answer(client):
    h = register(client)
    r = client.post("/api/ask", headers=h, json={"question": "What is the warranty?"}).json()
    cid, mid = r["conversation_id"], r["message"]["id"]
    s = client.post(f"/api/conversations/{cid}/messages/{mid}/stop", headers=h).json()
    assert s == {"stopped": True, "status": "failed"}
    jobs.drain()  # the waiting job must not run and must not overwrite the message
    m = client.get(f"/api/conversations/{cid}", headers=h).json()["messages"][-1]
    assert m["status"] == "failed" and m["error"] == "Stopped by you." and m["content"] == ""
    other = register(client, email="bob@example.com")
    assert client.post(f"/api/conversations/{cid}/messages/{mid}/stop", headers=other).status_code == 404
