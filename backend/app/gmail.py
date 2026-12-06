"""Gmail integration (read-only) via OAuth 2.0.

An API key cannot read a mailbox: Google requires the mailbox owner to grant consent through
OAuth. Flow:
  1. POST /api/gmail/connect -> Google consent URL (scope gmail.readonly). The `state` parameter
     is Fernet-encrypted {user id, PKCE verifier, browser nonce, expiry}, so it cannot be forged or
     replayed later. The nonce is also set as an HttpOnly cookie on the browser that started the flow;
     the callback requires both to match, so a consent link started from someone else's Echo account
     cannot attach your mailbox to their account (OAuth login-CSRF / account-linking attack).
  2. Google redirects to /api/gmail/callback -> code exchanged for tokens; only the refresh token
     is kept, encrypted with TOKEN_ENCRYPTION_KEY.
  3. POST /api/gmail/sync -> durable `gmail_sync` job imports matching messages as `email` sources
     (attachments become child sources). Re-syncing never duplicates (external_id = Gmail id).
  4. DELETE /api/gmail -> token revoked at Google and deleted here; imported emails stay until
     the user deletes them.
"""
from __future__ import annotations

import base64
import hmac
import json
import secrets
import logging
import time
from datetime import datetime, timezone
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import jobs
from .config import get_settings
from .extraction import UploadRejected, validate_upload
from .models import Document, GmailAccount, Job, utcnow

log = logging.getLogger("docmemory.gmail")
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
TOKEN_URI = "https://oauth2.googleapis.com/token"


class GmailNotConfigured(Exception):
    pass


def _fernet() -> Fernet:
    s = get_settings()
    if not s.gmail_configured:
        raise GmailNotConfigured("Gmail is not configured: set GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET "
                                 "and TOKEN_ENCRYPTION_KEY (see README, 'Gmail integration').")
    return Fernet(s.token_encryption_key.get_secret_value().encode())


def _client_config() -> dict:
    s = get_settings()
    return {"web": {"client_id": s.google_oauth_client_id,
                    "client_secret": s.google_oauth_client_secret.get_secret_value(),
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth", "token_uri": TOKEN_URI,
                    "redirect_uris": [s.google_oauth_redirect_uri]}}


def _flow(code_verifier: Optional[str] = None):
    from google_auth_oauthlib.flow import Flow

    f = Flow.from_client_config(_client_config(), scopes=SCOPES, redirect_uri=get_settings().google_oauth_redirect_uri,
                                code_verifier=code_verifier, autogenerate_code_verifier=code_verifier is None)
    return f


NONCE_COOKIE = "echo_gmail_nonce"


def authorization_url(user_id: str) -> tuple[str, str]:
    """Returns (consent URL, browser nonce). The caller must set the nonce as an HttpOnly cookie."""
    fer = _fernet()
    flow = _flow()
    nonce = secrets.token_urlsafe(32)
    # build the URL first so the flow generates its PKCE verifier, then seal it into state
    _, _ = flow.authorization_url(access_type="offline", prompt="consent", include_granted_scopes="true")
    state = fer.encrypt(json.dumps({"u": user_id, "v": flow.code_verifier, "n": nonce,
                                    "exp": time.time() + 600}).encode()).decode()
    url, _ = flow.authorization_url(access_type="offline", prompt="consent", include_granted_scopes="true",
                                    state=state)
    return url, nonce


def complete_authorization(db: Session, code: str, state: str, browser_nonce: Optional[str]) -> str:
    fer = _fernet()
    try:
        st = json.loads(fer.decrypt(state.encode(), ttl=900))
    except (InvalidToken, ValueError):
        raise PermissionError("Invalid or expired OAuth state")
    if st.get("exp", 0) < time.time():
        raise PermissionError("OAuth state expired - start again")
    if not browser_nonce or not hmac.compare_digest(str(st.get("n", "")), browser_nonce):
        raise PermissionError("OAuth flow was not started in this browser")
    flow = _flow(code_verifier=st["v"])
    flow.fetch_token(code=code)
    creds = flow.credentials
    if not creds.refresh_token:
        raise PermissionError("Google did not return a refresh token - remove the app's access in your Google "
                              "account and connect again")
    email = None
    try:
        email = _service(creds).users().getProfile(userId="me").execute().get("emailAddress")
    except Exception:  # profile is cosmetic
        pass
    acct = db.get(GmailAccount, st["u"]) or GmailAccount(owner_id=st["u"], refresh_token_enc=b"")
    acct.refresh_token_enc = fer.encrypt(creds.refresh_token.encode())
    acct.email = email
    db.add(acct)
    db.commit()
    log.info("gmail connected for user %s", st["u"])
    return st["u"]


def _credentials(acct: GmailAccount):
    from google.oauth2.credentials import Credentials

    s = get_settings()
    token = _fernet().decrypt(acct.refresh_token_enc).decode()
    return Credentials(token=None, refresh_token=token, token_uri=TOKEN_URI, client_id=s.google_oauth_client_id,
                       client_secret=s.google_oauth_client_secret.get_secret_value(), scopes=SCOPES)


def _service(creds):
    from googleapiclient.discovery import build

    return build("gmail", "v1", credentials=creds, cache_discovery=False)


_service_factory = None  # tests inject a fake Gmail service here


def set_service_factory(f) -> None:
    global _service_factory
    _service_factory = f


def status(db: Session, owner_id: str) -> dict:
    s = get_settings()
    acct = db.get(GmailAccount, owner_id)
    job = db.scalar(select(Job).where(Job.kind == "gmail_sync", Job.owner_id == owner_id)
                    .order_by(Job.created_at.desc()).limit(1))
    return {"configured": s.gmail_configured, "connected": acct is not None,
            "email": acct.email if acct else None,
            "last_sync_at": acct.last_sync_at if acct else None,
            "default_query": s.gmail_default_query, "max_messages": s.gmail_max_messages,
            "auto_sync_minutes": s.gmail_auto_sync_minutes,
            "last_job": ({"status": job.status, "error": job.last_error, "result": (job.payload or {}).get("result")}
                         if job else None)}


def enqueue_sync(db: Session, owner_id: str, query: Optional[str], max_messages: Optional[int]) -> Job:
    if db.get(GmailAccount, owner_id) is None:
        raise GmailNotConfigured("Connect a Gmail account first")
    s = get_settings()
    payload = {"query": (query or s.gmail_default_query)[:500],
               "max": max(1, min(int(max_messages or s.gmail_max_messages), 500))}
    job = jobs.enqueue(db, "gmail_sync", f"gmail_sync:{owner_id}:{int(time.time())}", None, owner_id=owner_id,
                       payload=payload)
    db.commit()
    return job


def auto_sync_all() -> int:
    """Queue a sync for every connected mailbox that has no sync waiting or running. Already-imported
    messages are skipped by external_id, so each run only fetches new mail."""
    from .db import SessionLocal

    if not get_settings().gmail_configured:
        return 0
    queued = 0
    with SessionLocal() as db:
        for owner_id in db.scalars(select(GmailAccount.owner_id)).all():
            busy = db.scalar(select(Job.id).where(Job.kind == "gmail_sync", Job.owner_id == owner_id,
                                                  Job.status.in_(("pending", "running"))).limit(1))
            if busy is None:
                enqueue_sync(db, owner_id, None, None)
                queued += 1
    return queued


def handle_sync(db: Session, job: Job) -> None:
    acct = db.get(GmailAccount, job.owner_id)
    if acct is None:
        raise jobs.PermanentJobError("Gmail account disconnected")
    try:
        svc = _service_factory(acct) if _service_factory else _service(_credentials(acct))
    except GmailNotConfigured as e:
        raise jobs.PermanentJobError(str(e))
    try:
        _import(db, svc, acct, job)
    except Exception as e:  # noqa: BLE001
        if type(e).__name__ == "RefreshError":  # google.auth.exceptions.RefreshError: revoked or expired grant
            raise jobs.PermanentJobError("Google rejected the stored Gmail authorization (revoked, expired or "
                                         "password changed). Disconnect and connect Gmail again.") from None
        status_code = getattr(getattr(e, "resp", None), "status", None)  # googleapiclient HttpError
        if status_code in (401, 403):
            raise jobs.PermanentJobError(f"Gmail API refused access (HTTP {status_code}). Check that the Gmail API "
                                         "is enabled in the Google Cloud project of the OAuth client (it can take "
                                         "a few minutes to apply), then sync again.") from None
        raise


def _import(db: Session, svc, acct: GmailAccount, job: Job) -> None:
    from .services import create_document

    q, limit = job.payload.get("query"), job.payload.get("max", 50)
    ids, token = [], None
    while len(ids) < limit:
        resp = svc.users().messages().list(userId="me", q=q, maxResults=min(100, limit - len(ids)),
                                           pageToken=token).execute()
        ids += [m["id"] for m in resp.get("messages", [])]
        token = resp.get("nextPageToken")
        if not token:
            break
    imported = skipped = rejected = 0
    reasons: dict[str, int] = {}
    for mid in ids[:limit]:
        ext = f"gmail:{mid}"
        if db.scalar(select(Document.id).where(Document.owner_id == acct.owner_id, Document.source_type == "gmail",
                                               Document.external_id == ext)):
            skipped += 1
            continue
        msg = svc.users().messages().get(userId="me", id=mid, format="raw").execute()
        data = base64.urlsafe_b64decode(msg["raw"] + "=" * (-len(msg["raw"]) % 4))
        try:
            kind, mime = validate_upload(data, f"gmail-{mid}.eml")
        except UploadRejected as e:
            rejected += 1
            reasons[str(e)] = reasons.get(str(e), 0) + 1  # e.g. size limit; never message content
            continue
        when = datetime.fromtimestamp(int(msg.get("internalDate", "0")) / 1000, tz=timezone.utc) \
            if msg.get("internalDate") else None
        create_document(db, acct.owner_id, f"gmail-{mid}.eml", kind, mime, data, source_type="gmail",
                        occurred_at=when, external_id=ext, commit=False)
        db.commit()  # one message at a time: a crash mid-sync keeps what was imported
        imported += 1
    acct.last_sync_at = utcnow()
    job.payload = {**job.payload, "result": {"found": len(ids), "imported": imported, "already_imported": skipped,
                                             "rejected": rejected, "rejected_reasons": reasons}}
    log.info("gmail sync: found=%d imported=%d skipped=%d rejected=%d", len(ids), imported, skipped, rejected)


def disconnect(db: Session, owner_id: str) -> None:
    acct = db.get(GmailAccount, owner_id)
    if acct is None:
        return
    try:
        import requests

        token = _fernet().decrypt(acct.refresh_token_enc).decode()
        requests.post("https://oauth2.googleapis.com/revoke", data={"token": token}, timeout=10)
    except Exception:  # revoke is best effort; the local token is deleted regardless
        log.warning("gmail token revoke failed (local token deleted anyway)")
    db.delete(acct)
    db.commit()
