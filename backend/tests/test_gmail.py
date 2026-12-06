"""Gmail integration with a fake Gmail API service (no network, no Google account)."""
import base64
import urllib.parse
import time
from email.message import EmailMessage

import pytest
from cryptography.fernet import Fernet

from app import gmail, jobs
from app.config import get_settings
from app.db import SessionLocal
from app.models import Document, GmailAccount

from .conftest import register


def _raw(subject: str, body: str) -> dict:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "mei@example.com", "team@example.com", subject
    m["Date"], m["Message-ID"] = "Mon, 02 Mar 2026 09:40:00 +0000", f"<{subject.replace(' ', '')}@example.com>"
    m.set_content(body)
    return {"raw": base64.urlsafe_b64encode(bytes(m)).decode().rstrip("="), "internalDate": "1772444400000"}


class FakeGmail:
    def __init__(self, msgs: dict):
        self._msgs = msgs
        self.list_calls = []

    def users(self):
        return self

    def messages(self):  # noqa: F811 - mimics googleapiclient's resource chain
        return self

    def list(self, userId, q, maxResults, pageToken=None):
        self.list_calls.append(q)
        ids = list(self._msgs)[:maxResults]
        return _Exec({"messages": [{"id": i} for i in ids]})

    def get(self, userId, id, format):
        assert format == "raw"
        return _Exec(self._msgs[id])


class _Exec:
    def __init__(self, v):
        self.v = v

    def execute(self):
        return self.v


@pytest.fixture
def gmail_env(monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    get_settings.cache_clear()
    yield
    gmail.set_service_factory(None)


def _connect(user_email="alice@example.com"):
    from sqlalchemy import select
    from app.models import User
    with SessionLocal() as db:
        uid = db.scalar(select(User.id).where(User.email == user_email))
        db.add(GmailAccount(owner_id=uid, email=user_email, refresh_token_enc=gmail._fernet().encrypt(b"refresh-tok")))
        db.commit()
        return uid


def test_status_when_not_configured(client):
    h = register(client)
    st = client.get("/api/gmail", headers=h).json()
    assert st["configured"] is False and st["connected"] is False
    assert client.post("/api/gmail/connect", headers=h).status_code == 409


def test_connect_url_has_readonly_scope_and_sealed_state(client, gmail_env):
    h = register(client)
    url = client.post("/api/gmail/connect", headers=h).json()["url"]
    assert url.startswith("https://accounts.google.com/") and "gmail.readonly" in url
    assert "code_challenge=" in url                      # PKCE
    state = url.split("state=")[1].split("&")[0]
    assert "alice" not in state                          # user id / verifier are encrypted, not readable


def test_callback_rejects_forged_state(client, gmail_env):
    r = client.get("/api/gmail/callback", params={"code": "x", "state": "forged"}, follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"].endswith("gmail=error")
    r = client.get("/api/gmail/callback", params={"error": "access_denied"}, follow_redirects=False)
    assert r.headers["location"].endswith("gmail=denied")


def test_sync_imports_emails_once_and_runs_pipeline(client, gmail_env):
    h = register(client)
    _connect()
    fake = FakeGmail({"m1": _raw("Wifi drops", "Drones lose wifi."), "m2": _raw("Budget", "Q1 is over plan.")})
    gmail.set_service_factory(lambda acct: fake)
    r = client.post("/api/gmail/sync", headers=h, json={"query": "newer_than:30d", "max_messages": 10})
    assert r.status_code == 200
    jobs.drain()
    docs = client.get("/api/documents", headers=h).json()
    assert sorted(d["title"] for d in docs) == ["Budget", "Wifi drops"]
    assert all(d["source_type"] == "gmail" and d["kind"] == "email" and d["status"] == "ready" for d in docs)
    assert fake.list_calls == ["newer_than:30d"]
    st = client.get("/api/gmail", headers=h).json()
    assert st["connected"] and st["last_job"]["result"]["imported"] == 2

    time.sleep(1.1)  # new idempotency key (one sync per second)
    client.post("/api/gmail/sync", headers=h, json={})
    jobs.drain()
    assert len(client.get("/api/documents", headers=h).json()) == 2       # no duplicates
    assert client.get("/api/gmail", headers=h).json()["last_job"]["result"]["already_imported"] == 2


def test_refresh_token_encrypted_and_disconnect(client, gmail_env, monkeypatch):
    h = register(client)
    uid = _connect()
    with SessionLocal() as db:
        assert b"refresh-tok" not in db.get(GmailAccount, uid).refresh_token_enc
    monkeypatch.setattr("requests.post", lambda *a, **k: None)  # no network for the revoke call
    assert client.delete("/api/gmail", headers=h).json() == {"connected": False}
    with SessionLocal() as db:
        assert db.get(GmailAccount, uid) is None


def test_sync_requires_connection_and_is_user_scoped(client, gmail_env):
    h = register(client)
    _connect()
    hb = register(client, "bob@example.com")
    assert client.post("/api/gmail/sync", headers=hb, json={}).status_code == 409
    assert client.get("/api/gmail", headers=hb).json()["connected"] is False


class _FakeFlow:
    """Stands in for google_auth_oauthlib's Flow during the code exchange (no network)."""
    seen_verifier = None

    def __init__(self, verifier):
        _FakeFlow.seen_verifier = verifier
        self.credentials = type("C", (), {"refresh_token": "rt-123"})()

    def fetch_token(self, code):
        assert code == "auth-code"


def _start(client, h, monkeypatch):
    r = client.post("/api/gmail/connect", headers=h)
    url = r.json()["url"]
    state = urllib.parse.unquote(url.split("state=")[1].split("&")[0])
    monkeypatch.setattr(gmail, "_flow", lambda code_verifier=None: _FakeFlow(code_verifier))
    gmail.set_service_factory(None)
    monkeypatch.setattr(gmail, "_service", lambda creds: (_ for _ in ()).throw(RuntimeError("no profile")))
    return state, r.cookies.get(gmail.NONCE_COOKIE)


def test_callback_connects_only_in_the_browser_that_started(client, gmail_env, monkeypatch):
    h = register(client)
    state, nonce = _start(client, h, monkeypatch)
    assert nonce                                                    # HttpOnly nonce cookie was set
    client.cookies.clear()
    # same state, but a different browser (no / wrong nonce cookie): rejected, nothing stored
    r = client.get("/api/gmail/callback", params={"code": "auth-code", "state": state}, follow_redirects=False)
    assert r.headers["location"].endswith("gmail=error")
    r = client.get("/api/gmail/callback", params={"code": "auth-code", "state": state},
                   cookies={gmail.NONCE_COOKIE: "forged"}, follow_redirects=False)
    assert r.headers["location"].endswith("gmail=error")
    assert client.get("/api/gmail", headers=h).json()["connected"] is False
    # the browser that started it: connected, refresh token stored encrypted, PKCE verifier carried through
    r = client.get("/api/gmail/callback", params={"code": "auth-code", "state": state},
                   cookies={gmail.NONCE_COOKIE: nonce}, follow_redirects=False)
    assert r.headers["location"].endswith("gmail=connected")
    assert _FakeFlow.seen_verifier and len(_FakeFlow.seen_verifier) >= 43
    assert client.get("/api/gmail", headers=h).json()["connected"] is True
    with SessionLocal() as db:
        acct = db.query(GmailAccount).one()
        assert b"rt-123" not in acct.refresh_token_enc and gmail._fernet().decrypt(acct.refresh_token_enc) == b"rt-123"


def test_revoked_token_fails_with_reconnect_message(client, gmail_env):
    h = register(client)
    _connect()

    class RefreshError(Exception):
        pass

    class Revoked(FakeGmail):
        def list(self, **kw):
            raise RefreshError("invalid_grant")

    gmail.set_service_factory(lambda acct: Revoked({}))
    client.post("/api/gmail/sync", headers=h, json={})
    jobs.drain()
    last = client.get("/api/gmail", headers=h).json()["last_job"]
    assert last["status"] == "failed" and "connect Gmail again" in last["error"]


def test_auto_sync_queues_once_per_mailbox(client, gmail_env):
    from sqlalchemy import select, func
    from app.models import Job
    register(client)
    uid = _connect()
    assert gmail.auto_sync_all() == 1
    assert gmail.auto_sync_all() == 0  # a sync is already waiting: no duplicate
    with SessionLocal() as db:
        n = db.scalar(select(func.count()).select_from(Job).where(Job.kind == "gmail_sync", Job.owner_id == uid))
    assert n == 1
