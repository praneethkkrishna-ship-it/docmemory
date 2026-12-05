"""Regressions found with a real Gmail import."""
from email.message import EmailMessage

from app import jobs
from app.extraction import validate_upload
from app.models import Job

from .conftest import register


def _gmail_like(n_received: int = 40) -> bytes:
    m = EmailMessage()
    # real Gmail messages start with many KB of routing / authentication headers before From:
    for i in range(n_received):
        m["Received"] = (f"from mail-{i}.example.net (mail-{i}.example.net. [192.0.2.{i % 250}]) by mx.google.com "
                         f"with ESMTPS id abc{i} for <me@example.com> (version=TLS1_3 cipher=TLS_AES_256_GCM_SHA384)")
    m["ARC-Seal"] = "i=1; a=rsa-sha256; t=1772444400; cv=none; d=google.com; s=arc-20240605; b=" + "x" * 400
    m["From"], m["To"], m["Subject"] = "mei@example.com", "me@example.com", "Wifi handover test results"
    m["Date"] = "Mon, 02 Mar 2026 09:40:00 +0000"
    m.set_content("Drones still lose the MQTT session when roaming between access points.")
    return bytes(m)


def test_email_with_long_routing_headers_is_accepted():
    data = _gmail_like()
    assert data.index(b"\nFrom:") > 4096          # the old 4 KB check rejected exactly these
    assert validate_upload(data, "gmail-123.eml")[0] == "email"


def test_new_source_is_keyword_searchable_before_knowledge_runs(client):
    h = register(client)
    r = client.post("/api/documents", headers=h,
                    files={"file": ("handover.eml", _gmail_like(), "message/rfc822")})
    assert r.status_code == 201
    # run only text extraction; leave the (slow, AI) knowledge job queued
    from app.db import SessionLocal
    while True:
        with SessionLocal() as db:
            j = db.query(Job).filter(Job.status == "pending", Job.kind != "knowledge").first()
            jid = j.id if j else None
        if jid is None:
            break
        jobs.run_job(jid)
    with SessionLocal() as db:
        assert db.query(Job).filter(Job.kind == "knowledge", Job.status == "pending").count() == 1
    hits = client.post("/api/search", headers=h, json={"q": "MQTT roaming"}).json()["results"]
    assert hits and hits[0]["title"] == "Wifi handover test results"
