"""FastAPI application: REST API under /api, optional static React build at /."""
from __future__ import annotations

import logging
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from . import agent, gmail, jobs, security, services
from .auth import create_token, current_user, hash_password, verify_password, verify_password_or_dummy
from .config import get_settings
from .db import get_db, get_engine
from .extraction import UploadRejected, tesseract_available, validate_upload
from .logging_config import configure_logging
from .models import (Conversation, Dataset, DatasetRow, Discovery, Document, Entity, ItemEntity, ItemLink,
                     KnowledgeItem, LLMUsage, Message, Page, User, UserSettings)
from .storage import get_storage

log = logging.getLogger("docmemory.api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    configure_logging(s.log_level)
    services.register_handlers()
    if get_engine().dialect.name != "postgresql":
        raise RuntimeError("Echo requires PostgreSQL (full-text search, JSONB, sandboxed SQL views)")
    log.info("starting env=%s ai_mode=%s storage=%s ocr=%s gmail=%s", s.environment, s.ai_mode, s.storage_backend,
             "tesseract" if tesseract_available() else "unavailable",
             "configured" if s.gmail_configured else "not configured")
    if s.run_worker:
        jobs.start_worker()
    yield
    jobs.stop_worker()


app = FastAPI(title="Echo - organizational memory", version="2.0.0", lifespan=lifespan)
_s = get_settings()
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in _s.cors_origins.split(",") if o.strip()],
                   allow_methods=["GET", "POST", "PUT", "DELETE"], allow_headers=["Authorization", "Content-Type"])
app.add_middleware(security.SecurityHeaders)


@app.middleware("http")
async def access_log(request: Request, call_next):
    t0 = time.perf_counter()
    response = await call_next(request)
    route = request.scope.get("route")
    path = getattr(route, "path", "unmatched")  # template only: no IDs, no query strings
    if path.startswith("/api"):
        log.info("%s %s %d %dms", request.method, path, response.status_code, (time.perf_counter() - t0) * 1000)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


# ------------------------------------------------------------------ schemas
class Credentials(BaseModel):  # login: any stored password works; the policy applies to new passwords
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


class GoogleSignIn(BaseModel):
    id_token: str = Field(min_length=20, max_length=8192)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


class PageOut(BaseModel):
    id: str
    document_id: str
    page_number: int
    label: Optional[str]
    start_s: Optional[float]
    end_s: Optional[float]
    status: str
    raw_text: Optional[str]
    raw_source: Optional[str]
    ocr_confidence: Optional[float]
    ai_text: Optional[str]
    ai_summary: Optional[str]
    ai_tags: Optional[list[str]]
    ai_model: Optional[str]
    ai_is_demo: bool
    ai_error: Optional[str]
    approved_text: Optional[str]
    approved_at: Optional[datetime]
    has_image: bool = False


class ApproveIn(BaseModel):
    text: str = Field(max_length=200_000)


class SearchIn(BaseModel):
    q: str = Field(min_length=1, max_length=300)
    limit: int = Field(default=10, ge=1, le=50)
    mode: str = Field(default="keyword", pattern="^(keyword|hybrid)$")


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    conversation_id: Optional[str] = None
    engine: Optional[Literal["gemini", "haystack"]] = None  # default: the user's setting


class SettingsIn(BaseModel):
    ai_engine: Literal["gemini", "haystack"]
    ocr_engine: Literal["tesseract", "gemini"]


class GmailSyncIn(BaseModel):
    query: Optional[str] = Field(default=None, max_length=500)
    max_messages: Optional[int] = Field(default=None, ge=1, le=500)


# ------------------------------------------------------------------ helpers
def _own_doc(db: Session, user: User, doc_id: str) -> Document:
    doc = db.get(Document, doc_id)
    if doc is None or doc.owner_id != user.id:  # 404 (not 403) so IDs can't be probed
        raise HTTPException(404, "Source not found")
    return doc


def _own_page(db: Session, user: User, page_id: str) -> Page:
    page = db.get(Page, page_id)
    if page is None or page.document.owner_id != user.id:
        raise HTTPException(404, "Passage not found")
    return page


def _doc_out(db: Session, d: Document, children: int = 0) -> dict:
    m = d.meta or {}
    return dict(id=d.id, parent_id=d.parent_id, filename=d.filename, title=d.title or d.filename, kind=d.kind,
                source_type=d.source_type, mime_type=d.mime_type, size_bytes=d.size_bytes, status=d.status,
                knowledge_status=d.knowledge_status, knowledge_error=d.knowledge_error, page_count=d.page_count,
                error=d.error, created_at=d.created_at, occurred_at=d.occurred_at, summary=d.summary,
                email={k: m.get(k) for k in ("from", "to", "cc", "subject")} if d.kind == "email" else None,
                duration_s=m.get("duration_s"), children=children,
                approved_pages=sum(1 for p in d.pages if p.approved_text is not None))


def _page_out(p: Page) -> dict:
    out = {k: getattr(p, k) for k in PageOut.model_fields if k != "has_image"}
    out["has_image"] = bool(p.image_key)
    return out


def _items_out(db: Session, items: list[KnowledgeItem]) -> list[dict]:
    if not items:
        return []
    ids = [i.id for i in items]
    ents: dict[str, list] = {}
    for ie, e in db.execute(select(ItemEntity, Entity).join(Entity, Entity.id == ItemEntity.entity_id)
                            .where(ItemEntity.item_id.in_(ids))).all():
        ents.setdefault(ie.item_id, []).append({"id": e.id, "name": e.name, "type": e.type, "role": ie.role})
    docs = {d.id: d for d in db.scalars(select(Document).where(Document.id.in_({i.document_id for i in items})))}
    pages = {p.id: p for p in db.scalars(select(Page).where(Page.id.in_({i.page_id for i in items if i.page_id})))}
    links: dict[str, list] = {}
    other = aliased(KnowledgeItem)
    for link, o in db.execute(select(ItemLink, other).join(other, or_(
            (ItemLink.src_item_id.in_(ids)) & (other.id == ItemLink.dst_item_id),
            (ItemLink.dst_item_id.in_(ids)) & (other.id == ItemLink.src_item_id)))).all():
        mine = link.src_item_id if link.src_item_id in ids else link.dst_item_id
        links.setdefault(mine, []).append({"relation": link.relation, "direction": "newer" if mine == link.src_item_id
                                           else "older", "explanation": link.explanation,
                                           "item": {"id": o.id, "title": o.title, "kind": o.kind,
                                                    "document_id": o.document_id, "page_id": o.page_id,
                                                    "occurred_on": o.occurred_on}})
    out = []
    for i in items:
        d, p = docs.get(i.document_id), pages.get(i.page_id)
        out.append({"id": i.id, "kind": i.kind, "title": i.title, "detail": i.detail, "rationale": i.rationale,
                    "evidence": i.evidence, "occurred_on": i.occurred_on, "status": i.status,
                    "owner_name": i.owner_name, "due_on": i.due_on, "document_id": i.document_id,
                    "source_title": (d.title or d.filename) if d else None, "source_kind": d.kind if d else None,
                    "page_id": i.page_id, "page_number": p.page_number if p else None, "page_label": (p.label or f"Page {p.page_number}") if p else None,
                    "review_state": p.review_state if p else None,
                    "entities": ents.get(i.id, []), "links": links.get(i.id, [])})
    return out


def _msg_out(m: Message) -> dict:
    return {"id": m.id, "role": m.role, "content": m.content, "citations": m.citations or [],
            "tool_calls": m.tool_calls or [], "error": m.error, "created_at": m.created_at,
            "status": m.status, "engine": m.engine, "model": m.model}


# ------------------------------------------------------------------ system
@app.get("/api/health")
def health():
    """Public: only what the sign-in page needs. Configuration details are in /api/system (signed in)."""
    s = get_settings()
    return {"status": "ok", "ai_mode": s.ai_mode, "ocr": "tesseract" if tesseract_available() else "unavailable",
            "registration": s.allow_registration, "google_signin": bool(s.google_signin_audiences)}


@app.get("/api/system")
def system(user: User = Depends(current_user)):
    s = get_settings()
    return {"status": "ok", "ai_mode": s.ai_mode, "gemini_model": s.gemini_model if s.ai_mode == "gemini" else None,
            "agent_model": s.agent_model if s.ai_mode == "gemini" else None,
            "embedding_model": s.embedding_model, "database": get_engine().dialect.name,
            "storage": s.storage_backend, "ocr": "tesseract" if tesseract_available() else "unavailable",
            "gmail": "configured" if s.gmail_configured else "not configured",
            "ollama_url": s.ollama_url, "ollama_chat_model": s.ollama_chat_model,
            "limits": {"max_upload_mb": s.max_upload_mb, "max_media_mb": s.max_media_mb,
                       "max_pages_per_document": s.max_pages_per_document,
                       "max_ai_pages_per_document": s.max_ai_pages_per_document,
                       "max_tokens_per_document": s.max_tokens_per_document,
                       "max_tokens_per_user_per_day": s.max_tokens_per_user_per_day}}


@app.post("/api/auth/register", response_model=TokenOut, status_code=201)
def register(body: Credentials, db: Session = Depends(get_db)):
    if not get_settings().allow_registration:
        raise HTTPException(403, "Registration is disabled. Ask an administrator for an account.")
    problem = security.password_problem(body.password, body.email)
    if problem:
        raise HTTPException(422, problem)
    if db.scalar(select(User.id).where(User.email == body.email.lower())) is not None:
        raise HTTPException(409, "Email already registered")
    if not security.signup_limit.take():
        raise HTTPException(429, security.SIGNUP_BUSY)
    user = User(email=body.email.lower(), password_hash=hash_password(body.password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Email already registered")
    return TokenOut(access_token=create_token(user))


@app.post("/api/auth/login", response_model=TokenOut)
def login(body: Credentials, request: Request, db: Session = Depends(get_db)):
    s = get_settings()
    ip = security.client_ip(request)
    if security.ip_throttle.blocked(ip):
        raise HTTPException(429, security.LOCKED_MESSAGE)
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    now = datetime.now(timezone.utc)
    if user is not None and user.locked_until and user.locked_until > now:
        verify_password_or_dummy(body.password, None)  # same timing as a normal attempt
        raise HTTPException(429, security.LOCKED_MESSAGE)
    if not verify_password_or_dummy(body.password, user.password_hash if user else None):
        security.ip_throttle.fail(ip)
        if user is not None:
            user.failed_logins = (user.failed_logins or 0) + 1
            if user.failed_logins >= s.login_max_failures:
                user.locked_until, user.failed_logins = now + timedelta(minutes=s.login_lock_minutes), 0
                log.warning("account locked after repeated failed sign-ins (user %s)", user.id)
            db.commit()
        raise HTTPException(401, "Invalid email or password")
    if user.failed_logins or user.locked_until:
        user.failed_logins, user.locked_until = 0, None
        db.commit()
    return TokenOut(access_token=create_token(user))


def verify_google_id_token(token: str, audiences: list[str]) -> dict:
    """Checks signature, expiry, issuer and audience with Google's public keys. Raises ValueError if invalid."""
    from google.auth.transport import requests as g_requests
    from google.oauth2 import id_token as g_id_token

    claims = g_id_token.verify_oauth2_token(token, g_requests.Request(), audience=audiences or None,
                                            clock_skew_in_seconds=10)
    if claims.get("aud") not in audiences:
        raise ValueError("wrong audience")
    return claims


@app.post("/api/auth/google", response_model=TokenOut)
def login_google(body: GoogleSignIn, request: Request, db: Session = Depends(get_db)):
    """"Continue with Google": exchanges a Google ID token for an Echo session. Only existing accounts
    with the same verified e-mail sign in; a new account is created only when registration is open."""
    s = get_settings()
    audiences = s.google_signin_audiences
    if not audiences:
        raise HTTPException(409, "Google sign-in is not configured on this server")
    ip = security.client_ip(request)
    if security.ip_throttle.blocked(ip):
        raise HTTPException(429, security.LOCKED_MESSAGE)
    try:
        claims = verify_google_id_token(body.id_token, audiences)
    except Exception:  # invalid, expired or forged token
        security.ip_throttle.fail(ip)
        raise HTTPException(401, "Google sign-in failed. Try again.")
    email = (claims.get("email") or "").lower()
    if not email or not claims.get("email_verified"):
        security.ip_throttle.fail(ip)
        raise HTTPException(401, "Your Google account has no verified e-mail address.")
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        if not s.allow_registration:
            security.ip_throttle.fail(ip)
            raise HTTPException(403, "No Echo account uses this Google e-mail. Ask an administrator to create one.")
        if not security.signup_limit.take():
            raise HTTPException(429, security.SIGNUP_BUSY)
        # Google-only account: a random password nobody knows, so it is used only through Google.
        user = User(email=email, password_hash=hash_password(secrets.token_urlsafe(32)))
        db.add(user)
        try:
            db.commit()
        except IntegrityError:  # created at the same moment by a second request
            db.rollback()
            user = db.scalar(select(User).where(User.email == email))
        log.info("account created with google sign-in (user %s)", user.id)
    if user.locked_until and user.locked_until > datetime.now(timezone.utc):
        raise HTTPException(429, security.LOCKED_MESSAGE)
    log.info("google sign-in (user %s)", user.id)
    return TokenOut(access_token=create_token(user))


@app.post("/api/auth/logout", status_code=204)
def logout(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Signs out everywhere: every token issued so far stops working."""
    user.token_version = (user.token_version or 0) + 1
    db.commit()
    return Response(status_code=204)


@app.post("/api/auth/password", response_model=TokenOut)
def change_password(body: PasswordChangeIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(403, "Current password is wrong")
    problem = security.password_problem(body.new_password, user.email)
    if problem:
        raise HTTPException(422, problem)
    user.password_hash = hash_password(body.new_password)
    user.token_version = (user.token_version or 0) + 1  # sign out other sessions
    db.commit()
    return TokenOut(access_token=create_token(user))


@app.get("/api/me")
def me(user: User = Depends(current_user)):
    return {"id": user.id, "email": user.email}


# ------------------------------------------------------------------ sources
@app.post("/api/documents", status_code=201)
async def upload(file: UploadFile = File(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    s = get_settings()
    data = await file.read(max(s.max_upload_bytes, s.max_media_bytes) + 1)
    try:
        kind, mime = validate_upload(data, file.filename)
    except UploadRejected as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e))
    doc = services.create_document(db, user.id, file.filename or "upload", kind, mime, data)
    return _doc_out(db, doc)


@app.get("/api/documents")
def list_documents(kind: Optional[str] = None, include_children: bool = False, user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    q = select(Document).where(Document.owner_id == user.id)
    if not include_children:
        q = q.where(Document.parent_id.is_(None))
    if kind:
        q = q.where(Document.kind == kind)
    docs = db.scalars(q.order_by(func.coalesce(Document.occurred_at, Document.created_at).desc())).all()
    counts = dict(db.execute(select(Document.parent_id, func.count()).where(
        Document.owner_id == user.id, Document.parent_id.is_not(None)).group_by(Document.parent_id)).all())
    return [_doc_out(db, d, counts.get(d.id, 0)) for d in docs]


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = _own_doc(db, user, doc_id)
    children = db.scalars(select(Document).where(Document.parent_id == d.id).order_by(Document.occurred_at,
                                                                                       Document.created_at)).all()
    datasets = db.scalars(select(Dataset).where(Dataset.document_id == d.id)).all()
    pages = [{"id": p.id, "page_number": p.page_number, "label": p.label or f"Page {p.page_number}",
              "status": p.status, "raw_source": p.raw_source, "ai_error": p.ai_error, "ai_is_demo": p.ai_is_demo,
              "approved": p.approved_text is not None, "start_s": p.start_s} for p in d.pages]
    return {**_doc_out(db, d, len(children)), "meta": d.meta, "pages": pages,
            "children_list": [_doc_out(db, c) for c in children],
            "datasets": [{"id": x.id, "sheet_name": x.sheet_name, "columns": x.columns, "row_count": x.row_count,
                          "page_id": x.page_id} for x in datasets],
            "tokens_used": services.tokens_used_for_document(db, d.id)}


@app.get("/api/datasets/{ds_id}/rows")
def dataset_rows(ds_id: str, offset: int = 0, limit: int = 100, user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    ds = db.get(Dataset, ds_id)
    if ds is None or ds.owner_id != user.id:
        raise HTTPException(404, "Dataset not found")
    rows = db.scalars(select(DatasetRow).where(DatasetRow.dataset_id == ds.id).order_by(DatasetRow.row_number)
                      .offset(max(0, offset)).limit(max(1, min(limit, 500)))).all()
    return {"columns": ds.columns, "row_count": ds.row_count, "rows": [r.data for r in rows]}


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return services.delete_document(db, _own_doc(db, user, doc_id))


@app.post("/api/documents/{doc_id}/reanalyse")
def reanalyse(doc_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = _own_doc(db, user, doc_id)
    if d.status != "ready":
        raise HTTPException(409, "Source text is not ready yet")
    services.reanalyse(db, d)
    db.commit()
    return _doc_out(db, d)


@app.get("/api/documents/{doc_id}/knowledge")
def document_knowledge(doc_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = _own_doc(db, user, doc_id)
    items = db.scalars(select(KnowledgeItem).where(KnowledgeItem.document_id == d.id)
                       .order_by(KnowledgeItem.created_at)).all()
    return _items_out(db, list(items))


@app.get("/api/documents/{doc_id}/source")
def get_source(doc_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = _own_doc(db, user, doc_id)
    # attachment disposition + nosniff: user-supplied HTML/email content is never rendered by the browser
    inline = d.kind in ("pdf", "image", "audio", "video")
    return Response(get_storage().get(d.storage_key), media_type=d.mime_type if inline else "application/octet-stream",
                    headers={"Content-Disposition": "inline" if inline else "attachment",
                             "Cache-Control": "private, no-store"})


@app.get("/api/pages/{page_id}", response_model=PageOut)
def get_page(page_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _page_out(_own_page(db, user, page_id))


@app.get("/api/pages/{page_id}/image")
def get_page_image(page_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = _own_page(db, user, page_id)
    if not p.image_key:
        raise HTTPException(404, "No image")
    return Response(get_storage().get(p.image_key), media_type="image/png",
                    headers={"Cache-Control": "private, no-store"})


@app.post("/api/pages/{page_id}/approve", response_model=PageOut)
def approve(page_id: str, body: ApproveIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = _own_page(db, user, page_id)
    services.approve_page(db, p, user, body.text)
    db.commit()
    return _page_out(p)


@app.post("/api/pages/{page_id}/unapprove", response_model=PageOut)
def unapprove(page_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = _own_page(db, user, page_id)
    services.unapprove_page(db, p)
    db.commit()
    return _page_out(p)


@app.post("/api/pages/{page_id}/retry-ai", response_model=PageOut)
def retry_ai(page_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = _own_page(db, user, page_id)
    services.retry_suggestion(db, p)
    db.commit()
    return _page_out(p)


# ------------------------------------------------------------------ search & ask
@app.post("/api/search")  # POST so queries never appear in URLs / access logs
def search(body: SearchIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    t0 = time.perf_counter()
    note = None
    if body.mode == "hybrid":
        try:
            res = services.hybrid_search(db, user.id, body.q, body.limit)
            results = [{**r, "score": None} for r in res]
        except services.AIError as e:
            note, results = f"Semantic search unavailable ({e}); showing keyword results.", \
                services.search(db, user.id, body.q, body.limit)
    else:
        results = services.search(db, user.id, body.q, body.limit)
    return {"results": results, "took_ms": int((time.perf_counter() - t0) * 1000), "note": note,
            "highlight": [services.HL_START, services.HL_END]}


@app.get("/api/settings")
def get_user_settings(user: User = Depends(current_user), db: Session = Depends(get_db)):
    from .haystack_engine import ollama_status, whisper_available

    s = get_settings()
    st = services.user_settings(db, user.id)
    return {"ai_engine": st.ai_engine, "ocr_engine": st.ocr_engine,
            "engines": {
                "gemini": {"available": s.ai_mode == "gemini", "mode": s.ai_mode, "model": s.gemini_model,
                           "agent_model": s.agent_model, "embedding_model": s.embedding_model},
                "haystack": {**ollama_status(), "whisper_model": s.whisper_model,
                             "whisper_available": whisper_available()},
                "tesseract": {"available": tesseract_available()}}}


@app.put("/api/settings")
def put_user_settings(body: SettingsIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    st = db.get(UserSettings, user.id) or UserSettings(owner_id=user.id)
    st.ai_engine, st.ocr_engine = body.ai_engine, body.ocr_engine
    db.add(st)
    db.commit()
    return get_user_settings(user, db)


@app.post("/api/ask", status_code=202)
def ask(body: AskIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Starts a background answer job; poll GET /api/conversations/{id} until the message is not 'processing'."""
    msg = agent.ask(db, user.id, body.question, body.conversation_id, body.engine)
    conv = db.get(Conversation, msg.conversation_id)
    return {"conversation_id": conv.id, "title": conv.title, "message": _msg_out(msg)}


@app.get("/api/conversations")
def conversations(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(Conversation).where(Conversation.owner_id == user.id)
                      .order_by(Conversation.created_at.desc()).limit(100)).all()
    return [{"id": c.id, "title": c.title, "created_at": c.created_at} for c in rows]


@app.get("/api/conversations/{cid}")
def conversation(cid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = db.get(Conversation, cid)
    if c is None or c.owner_id != user.id:
        raise HTTPException(404, "Conversation not found")
    return {"id": c.id, "title": c.title, "messages": [_msg_out(m) for m in c.messages]}


@app.post("/api/conversations/{cid}/messages/{mid}/stop")
def stop_answer(cid: str, mid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Stops an answer that is still being written. A waiting answer never starts; a running one stops before
    its next model call (the call in progress, at most a few minutes on CPU, finishes first)."""
    msg = db.get(Message, mid)
    conv = db.get(Conversation, cid)
    if msg is None or conv is None or conv.owner_id != user.id or msg.conversation_id != cid:
        raise HTTPException(404, "Message not found")
    if msg.status != "processing":
        return {"stopped": False, "status": msg.status}
    from . import jobs as _jobs
    _jobs.request_stop(mid)
    msg.status, msg.error = "failed", "Stopped by you."
    db.execute(text("UPDATE jobs SET status='failed', last_error='Stopped by you.', updated_at=now() "
                    "WHERE kind='answer' AND status='pending' AND payload->>'message_id' = :m"), {"m": mid})
    db.commit()
    return {"stopped": True, "status": "failed"}


@app.delete("/api/conversations/{cid}")
def delete_conversation(cid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = db.get(Conversation, cid)
    if c is None or c.owner_id != user.id:
        raise HTTPException(404, "Conversation not found")
    db.delete(c)
    db.commit()
    return {"deleted": True}


@app.get("/api/schema")
def schema(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """What Gemini is told about the database (transparency)."""
    s = get_settings()
    return {"schema": agent.SCHEMA_DOC.replace("{row_limit}", str(s.sql_row_limit)),
            "context": agent.datasets_context(db, user.id)}


# ------------------------------------------------------------------ knowledge
@app.get("/api/knowledge")
def knowledge(kind: Optional[str] = None, q: Optional[str] = None, entity_id: Optional[str] = None,
              limit: int = 200, user: User = Depends(current_user), db: Session = Depends(get_db)):
    stmt = select(KnowledgeItem).where(KnowledgeItem.owner_id == user.id)
    if kind:
        stmt = stmt.where(KnowledgeItem.kind == kind)
    if q:
        like = f"%{q[:100]}%"
        stmt = stmt.where(or_(KnowledgeItem.title.ilike(like), KnowledgeItem.detail.ilike(like),
                              KnowledgeItem.owner_name.ilike(like)))
    if entity_id:
        stmt = stmt.join(ItemEntity, ItemEntity.item_id == KnowledgeItem.id).where(ItemEntity.entity_id == entity_id)
    items = db.scalars(stmt.order_by(KnowledgeItem.occurred_on.desc().nulls_last(), KnowledgeItem.created_at.desc())
                       .limit(max(1, min(limit, 500)))).all()
    return _items_out(db, list(items))


@app.get("/api/entities")
def entities(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.execute(select(Entity, func.count(ItemEntity.item_id)).outerjoin(
        ItemEntity, ItemEntity.entity_id == Entity.id).where(Entity.owner_id == user.id)
        .group_by(Entity.id).order_by(func.count(ItemEntity.item_id).desc(), Entity.name).limit(500)).all()
    return [{"id": e.id, "name": e.name, "type": e.type, "items": n} for e, n in rows]


@app.get("/api/graph")
def graph(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Entity co-occurrence graph (entities linked when they appear in the same knowledge item)."""
    ents = db.execute(select(Entity, func.count(ItemEntity.item_id)).join(
        ItemEntity, ItemEntity.entity_id == Entity.id).where(Entity.owner_id == user.id)
        .group_by(Entity.id).order_by(func.count(ItemEntity.item_id).desc()).limit(80)).all()
    ids = [e.id for e, _ in ents]
    a, b = aliased(ItemEntity), aliased(ItemEntity)
    edges = db.execute(select(a.entity_id, b.entity_id, func.count()).join(b, (a.item_id == b.item_id) & (
        a.entity_id < b.entity_id)).where(a.entity_id.in_(ids), b.entity_id.in_(ids))
        .group_by(a.entity_id, b.entity_id)).all()
    return {"nodes": [{"id": e.id, "name": e.name, "type": e.type, "items": n} for e, n in ents],
            "edges": [{"source": s_, "target": t_, "weight": w} for s_, t_, w in edges]}


@app.get("/api/conflicts")
def conflicts(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Decisions/facts that were contradicted or updated by later sources (memory evolution)."""
    links = db.scalars(select(ItemLink).where(ItemLink.owner_id == user.id,
                                              ItemLink.relation.in_(("contradicts", "updates")))
                       .order_by(ItemLink.created_at.desc()).limit(200)).all()
    items = {i["id"]: i for i in _items_out(db, list(db.scalars(select(KnowledgeItem).where(
        KnowledgeItem.id.in_({l.src_item_id for l in links} | {l.dst_item_id for l in links})))))}
    return [{"id": l.id, "relation": l.relation, "explanation": l.explanation, "newer": items.get(l.src_item_id),
             "older": items.get(l.dst_item_id)} for l in links]


@app.get("/api/discoveries")
def discoveries(include_dismissed: bool = False, user: User = Depends(current_user), db: Session = Depends(get_db)):
    q = select(Discovery, ItemLink).join(ItemLink, ItemLink.id == Discovery.link_id).where(
        Discovery.owner_id == user.id)
    if not include_dismissed:
        q = q.where(Discovery.dismissed.is_(False))
    rows = db.execute(q.order_by(Discovery.created_at.desc()).limit(100)).all()
    items = {i["id"]: i for i in _items_out(db, list(db.scalars(select(KnowledgeItem).where(KnowledgeItem.id.in_(
        {l.src_item_id for _, l in rows} | {l.dst_item_id for _, l in rows})))))}
    return [{"id": d.id, "headline": d.headline, "explanation": d.explanation, "relation": l.relation,
             "score": l.score, "created_at": d.created_at, "dismissed": d.dismissed,
             "new_item": items.get(l.src_item_id), "past_item": items.get(l.dst_item_id)} for d, l in rows]


@app.post("/api/discoveries/{did}/dismiss")
def dismiss_discovery(did: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = db.get(Discovery, did)
    if d is None or d.owner_id != user.id:
        raise HTTPException(404, "Discovery not found")
    d.dismissed = True
    db.commit()
    return {"dismissed": True}


@app.get("/api/analytics")
def analytics(user: User = Depends(current_user), db: Session = Depends(get_db)):
    by_kind = dict(db.execute(select(Document.kind, func.count()).where(Document.owner_id == user.id)
                              .group_by(Document.kind)).all())
    items = dict(db.execute(select(KnowledgeItem.kind, func.count()).where(KnowledgeItem.owner_id == user.id)
                            .group_by(KnowledgeItem.kind)).all())
    open_actions = db.scalar(select(func.count()).select_from(KnowledgeItem).where(
        KnowledgeItem.owner_id == user.id, KnowledgeItem.kind == "action_item",
        func.coalesce(KnowledgeItem.status, "open").notin_(("done", "closed", "completed"))))
    usage = db.execute(select(LLMUsage.purpose, func.count(), func.coalesce(func.sum(LLMUsage.total_tokens), 0),
                              func.coalesce(func.avg(LLMUsage.latency_ms), 0)).where(LLMUsage.owner_id == user.id)
                       .group_by(LLMUsage.purpose)).all()
    pending = db.scalar(select(func.count()).select_from(Document).where(
        Document.owner_id == user.id, or_(Document.status.in_(("queued", "processing")),
                                          Document.knowledge_status == "processing")))
    return {"sources_by_kind": by_kind, "items_by_kind": items, "open_action_items": open_actions,
            "entities": db.scalar(select(func.count()).select_from(Entity).where(Entity.owner_id == user.id)),
            "discoveries": db.scalar(select(func.count()).select_from(Discovery).where(
                Discovery.owner_id == user.id, Discovery.dismissed.is_(False))),
            "conflicts": db.scalar(select(func.count()).select_from(ItemLink).where(
                ItemLink.owner_id == user.id, ItemLink.relation.in_(("contradicts", "updates")))),
            "processing": pending,
            "ai_usage": [{"purpose": p, "calls": c, "tokens": int(t), "avg_latency_ms": int(l)}
                         for p, c, t, l in usage]}


@app.get("/api/usage")
def usage(user: User = Depends(current_user), db: Session = Depends(get_db)):
    s = get_settings()
    q = select(func.count(), func.coalesce(func.sum(LLMUsage.prompt_tokens), 0),
               func.coalesce(func.sum(LLMUsage.output_tokens), 0), func.coalesce(func.sum(LLMUsage.total_tokens), 0),
               func.sum(LLMUsage.cost_usd)).where(LLMUsage.owner_id == user.id)
    calls, p, o, t, cost = db.execute(q).one()
    return {"calls": calls, "prompt_tokens": int(p), "output_tokens": int(o), "total_tokens": int(t),
            "cost_usd": float(cost) if cost is not None else None,
            "pricing_configured": s.gemini_input_usd_per_mtok is not None,
            "tokens_last_24h": services.tokens_used_today(db, user.id),
            "daily_limit": s.max_tokens_per_user_per_day}


# ------------------------------------------------------------------ gmail
@app.get("/api/gmail")
def gmail_status(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return gmail.status(db, user.id)


@app.post("/api/gmail/connect")
def gmail_connect(response: Response, user: User = Depends(current_user)):
    try:
        url, nonce = gmail.authorization_url(user.id)
    except gmail.GmailNotConfigured as e:
        raise HTTPException(409, str(e))
    # binds the OAuth flow to this browser; SameSite=Lax is sent on Google's top-level redirect back
    response.set_cookie(gmail.NONCE_COOKIE, nonce, max_age=900, httponly=True, samesite="lax",
                        secure=get_settings().google_oauth_redirect_uri.startswith("https://"),
                        path="/api/gmail/callback")
    return {"url": url}


@app.get("/api/gmail/callback", include_in_schema=False)
def gmail_callback(request: Request, code: Optional[str] = None, state: Optional[str] = None,
                   error: Optional[str] = None, db: Session = Depends(get_db)):
    base = get_settings().frontend_url.rstrip("/")

    def done(result: str):
        r = RedirectResponse(f"{base}/#/sources?gmail={result}")
        r.delete_cookie(gmail.NONCE_COOKIE, path="/api/gmail/callback")  # one-time use
        return r

    if error or not code or not state:
        return done("denied")
    try:
        gmail.complete_authorization(db, code, state, request.cookies.get(gmail.NONCE_COOKIE))
    except (PermissionError, gmail.GmailNotConfigured) as e:
        log.warning("gmail callback rejected (%s)", e)
        return done("error")
    except Exception as e:  # token exchange failed
        log.warning("gmail callback failed (%s)", type(e).__name__)
        return done("error")
    return done("connected")


@app.post("/api/gmail/sync")
def gmail_sync(body: GmailSyncIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        job = gmail.enqueue_sync(db, user.id, body.query, body.max_messages)
    except gmail.GmailNotConfigured as e:
        raise HTTPException(409, str(e))
    return {"job_id": job.id, "status": job.status}


@app.delete("/api/gmail")
def gmail_disconnect(user: User = Depends(current_user), db: Session = Depends(get_db)):
    gmail.disconnect(db, user.id)
    return {"connected": False}


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.error("unhandled error on %s (%s)", getattr(request.scope.get("route"), "path", "?"), type(exc).__name__)
    return JSONResponse({"detail": "Internal server error"}, status_code=500)


# ------------------------------------------------------------------ static frontend (production image)
if _s.frontend_dist and Path(_s.frontend_dist).is_dir():
    dist = Path(_s.frontend_dist)
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(404)
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})
