"""Authentication hardening and HTTP security headers."""
from app.config import get_settings
from app.db import SessionLocal
from app.models import User

from .conftest import register


def test_password_policy_on_register(client):
    for pw, why in [("short1", "at least 10"), ("onlyletters", "digit or symbol"), ("password123", "too common"),
                    ("alice-is-great-1", "email name")]:
        r = client.post("/api/auth/register", json={"email": "alice@example.com", "password": pw})
        assert r.status_code == 422 and why in r.json()["detail"], (pw, r.text)
    register(client)


def test_account_locks_after_repeated_failures(client, monkeypatch):
    monkeypatch.setenv("LOGIN_MAX_FAILURES", "3")
    get_settings.cache_clear()
    register(client)
    bad = {"email": "alice@example.com", "password": "wrong-password-1"}
    assert [client.post("/api/auth/login", json=bad).status_code for _ in range(3)] == [401, 401, 401]
    # locked: even the right password is refused for now, with a generic message
    r = client.post("/api/auth/login", json={"email": "alice@example.com", "password": "correct-horse-1"})
    assert r.status_code == 429 and "Too many" in r.json()["detail"]
    with SessionLocal() as db:
        db.query(User).update({User.locked_until: None})
        db.commit()
    assert client.post("/api/auth/login", json={"email": "alice@example.com", "password": "correct-horse-1"}).status_code == 200


def test_ip_throttle_against_password_spraying(client, monkeypatch):
    monkeypatch.setenv("LOGIN_MAX_FAILURES_PER_IP", "4")
    get_settings.cache_clear()
    codes = [client.post("/api/auth/login", json={"email": f"u{i}@example.com", "password": "Spray-123456"}).status_code
             for i in range(6)]
    assert codes[:4] == [401] * 4 and codes[4:] == [429, 429]


def test_unknown_and_wrong_password_look_the_same(client):
    register(client)
    a = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "whatever-123"})
    b = client.post("/api/auth/login", json={"email": "alice@example.com", "password": "whatever-123"})
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


def test_logout_revokes_tokens_everywhere(client):
    h = register(client)
    h2 = {"Authorization": "Bearer " + client.post("/api/auth/login", json={
        "email": "alice@example.com", "password": "correct-horse-1"}).json()["access_token"]}
    assert client.get("/api/me", headers=h2).status_code == 200
    assert client.post("/api/auth/logout", headers=h).status_code == 204
    assert client.get("/api/me", headers=h).status_code == 401
    assert client.get("/api/me", headers=h2).status_code == 401   # the other device is signed out too


def test_change_password(client):
    h = register(client)
    r = client.post("/api/auth/password", headers=h, json={"current_password": "nope", "new_password": "New-secret-99"})
    assert r.status_code == 403
    r = client.post("/api/auth/password", headers=h, json={"current_password": "correct-horse-1", "new_password": "short"})
    assert r.status_code == 422
    r = client.post("/api/auth/password", headers=h,
                    json={"current_password": "correct-horse-1", "new_password": "New-secret-99"})
    assert r.status_code == 200
    assert client.get("/api/me", headers=h).status_code == 401           # old token revoked
    assert client.get("/api/me", headers={"Authorization": "Bearer " + r.json()["access_token"]}).status_code == 200
    assert client.post("/api/auth/login", json={"email": "alice@example.com", "password": "New-secret-99"}).status_code == 200


def test_registration_can_be_disabled(client, monkeypatch):
    monkeypatch.setenv("ALLOW_REGISTRATION", "false")
    get_settings.cache_clear()
    r = client.post("/api/auth/register", json={"email": "x@example.com", "password": "Long-enough-1"})
    assert r.status_code == 403


def test_public_health_hides_configuration_and_headers_are_set(client):
    r = client.get("/api/health")
    assert set(r.json()) <= {"status", "ai_mode", "ocr", "registration", "google_signin"}
    for k in ("Content-Security-Policy", "X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy"):
        assert k in r.headers
    assert "frame-ancestors 'self'" in r.headers["Content-Security-Policy"]
    assert r.headers["Cache-Control"] == "no-store"
    assert client.get("/api/system").status_code == 401
    h = register(client)
    assert "limits" in client.get("/api/system", headers=h).json()


def test_tampered_or_unsigned_tokens_rejected(client):
    import jwt
    h = register(client)
    tok = h["Authorization"].split()[1]
    claims = jwt.decode(tok, options={"verify_signature": False})
    forged = jwt.encode(claims, "not-the-secret", algorithm="HS256")
    none_alg = jwt.encode(claims, None, algorithm="none")
    for t in (forged, none_alg, tok[:-3] + "abc"):
        assert client.get("/api/me", headers={"Authorization": f"Bearer {t}"}).status_code == 401


def test_google_signin(client, monkeypatch):
    from app import main as m
    from app.config import get_settings
    from .conftest import register
    register(client)  # alice@example.com
    monkeypatch.setenv("GOOGLE_SIGNIN_CLIENT_IDS", "echo-client.apps.googleusercontent.com")
    get_settings.cache_clear()
    claims = {"aud": "echo-client.apps.googleusercontent.com", "email": "Alice@example.com", "email_verified": True}
    monkeypatch.setattr(m, "verify_google_id_token", lambda tok, aud: dict(claims))
    r = client.post("/api/auth/google", json={"id_token": "x" * 40})
    assert r.status_code == 200
    me = client.get("/api/me", headers={"Authorization": "Bearer " + r.json()["access_token"]})
    assert me.json()["email"] == "alice@example.com"
    claims["email_verified"] = False
    assert client.post("/api/auth/google", json={"id_token": "x" * 40}).status_code == 401
    claims.update(email_verified=True, email="stranger@example.com")
    monkeypatch.setenv("ALLOW_REGISTRATION", "false")
    get_settings.cache_clear()
    assert client.post("/api/auth/google", json={"id_token": "x" * 40}).status_code == 403  # closed: no account
    monkeypatch.setenv("ALLOW_REGISTRATION", "true")
    get_settings.cache_clear()
    r = client.post("/api/auth/google", json={"id_token": "x" * 40})  # open: account created on first sign-in
    assert r.status_code == 200
    me = client.get("/api/me", headers={"Authorization": "Bearer " + r.json()["access_token"]})
    assert me.json()["email"] == "stranger@example.com"
    r2 = client.post("/api/auth/google", json={"id_token": "x" * 40})  # second time: same account
    assert client.get("/api/me", headers={"Authorization": "Bearer " + r2.json()["access_token"]}).json()["id"]         == me.json()["id"]

    def bad(tok, aud):
        raise ValueError("forged")
    monkeypatch.setattr(m, "verify_google_id_token", bad)
    assert client.post("/api/auth/google", json={"id_token": "x" * 40}).status_code == 401
    assert client.get("/api/health").json()["google_signin"] is True
    get_settings.cache_clear()


def test_google_audience_check():
    from app import main as m
    import pytest
    with pytest.raises(Exception):
        m.verify_google_id_token("not-a-real-token-but-long-enough", ["echo-client.apps.googleusercontent.com"])


def test_signup_cap(client, monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("MAX_SIGNUPS_PER_HOUR", "2")
    get_settings.cache_clear()
    pw = "correct-horse-9"
    codes = [client.post("/api/auth/register", json={"email": f"u{i}@example.com", "password": pw}).status_code
             for i in range(3)]
    assert codes == [201, 201, 429]
    # an e-mail that is already taken says so without using up the cap
    assert client.post("/api/auth/register", json={"email": "u0@example.com", "password": pw}).status_code == 409
    get_settings.cache_clear()
