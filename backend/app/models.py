"""ORM models for the Echo organizational memory.

Layers
------
Sources        documents  (one row per uploaded file / email / recording; kind + metadata)
Passages       pages      (PDF page, slide, sheet, email body, transcript segment, ...)
                 raw_text       what extraction produced (embedded text, OCR, parser, transcript)
                 ai_text        Gemini's suggested OCR correction (scanned pages only)
                 approved_text  human-approved text (always wins when present)
Search index   search_entries (one per passage: best available text, review state, embedding)
Structured     datasets / dataset_rows (spreadsheet sheets as queryable JSON rows)
Knowledge      entities, knowledge_items, item_entities, item_links (graph)
Proactive      discoveries ("forgotten knowledge" surfaced when new sources arrive)
Conversation   conversations / messages (Q&A with citations and the SQL that was run)
Infra          jobs (durable queue), llm_usage (tokens, no content), gmail_accounts

Deletion cascades: Document -> Page -> SearchEntry / KnowledgeItem / Dataset / Job / Discovery.
Blobs are removed by app.services.delete_document before the DB rows.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy import (JSON, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, LargeBinary,
                        String, Text, UniqueConstraint)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return str(uuid.uuid4())


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # incremented on sign-out / password change: every token issued before becomes invalid
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class Document(Base):
    """A knowledge source."""
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[Optional[str]] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=True,
                                                     index=True)  # email attachment -> email, mbox -> messages
    filename: Mapped[str] = mapped_column(String(255))
    title: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # pdf | image | pptx | docx | spreadsheet | text | email | mailbox | audio | video
    kind: Mapped[str] = mapped_column(String(16), default="pdf")
    source_type: Mapped[str] = mapped_column(String(16), default="upload")  # upload | gmail
    mime_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(String(512))
    meta: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)  # email headers, duration, ...
    occurred_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    external_id: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)  # e.g. Gmail message id
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # queued -> processing -> ready | failed
    status: Mapped[str] = mapped_column(String(32), default="queued")
    # pending -> processing -> done | failed | skipped
    knowledge_status: Mapped[str] = mapped_column(String(16), default="pending")
    knowledge_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    pages: Mapped[list["Page"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", passive_deletes=True,
        order_by="Page.page_number")


class Page(Base):
    """A passage of a source."""
    __tablename__ = "pages"
    __table_args__ = (UniqueConstraint("document_id", "page_number", name="uq_page_doc_num"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    page_number: Mapped[int] = mapped_column(Integer)  # 1-based order within the source
    label: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)  # "Slide 3", "00:03:00-00:06:00"
    start_s: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # transcript segments
    end_s: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    image_key: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)

    raw_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # pdf_text | ocr | ocr_unavailable | pptx | docx | spreadsheet | text | email | transcript
    raw_source: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    ocr_confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    extraction_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    ai_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ai_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ai_tags: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    ai_model: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    ai_is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ai_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    approved_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)

    # extracted | suggesting | suggested | ai_failed | approved | final (no AI step needed)
    status: Mapped[str] = mapped_column(String(32), default="extracted")

    document: Mapped[Document] = relationship(back_populates="pages")

    @property
    def best_text(self) -> str:
        return self.approved_text or self.ai_text or self.raw_text or ""

    @property
    def review_state(self) -> str:
        if self.approved_text is not None:
            return "approved"
        if self.ai_text is not None:
            return "ai_corrected"
        return "extracted"


class SearchEntry(Base):
    """One row per indexed passage. PostgreSQL adds a generated `tsv` column + GIN index."""
    __tablename__ = "search_entries"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    page_id: Mapped[str] = mapped_column(ForeignKey("pages.id", ondelete="CASCADE"), unique=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    content: Mapped[str] = mapped_column(Text)
    review_state: Mapped[str] = mapped_column(String(16), default="extracted")
    embedding: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)  # float32 vector
    embedding_model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)  # vectors only compared within a model
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Dataset(Base):
    """A spreadsheet sheet / CSV, stored as rows so Gemini can query it with SQL."""
    __tablename__ = "datasets"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    page_id: Mapped[Optional[str]] = mapped_column(ForeignKey("pages.id", ondelete="CASCADE"), nullable=True)
    sheet_name: Mapped[str] = mapped_column(String(200))
    columns: Mapped[list] = mapped_column(JSON)  # [{"name":..., "type": "number|text|date"}]
    row_count: Mapped[int] = mapped_column(Integer, default=0)


class DatasetRow(Base):
    __tablename__ = "dataset_rows"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("datasets.id", ondelete="CASCADE"), index=True)
    row_number: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(JSONB)


class Entity(Base):
    __tablename__ = "entities"
    __table_args__ = (UniqueConstraint("owner_id", "type", "norm_name", name="uq_entity"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    type: Mapped[str] = mapped_column(String(16))  # person | project | team | system | organization | topic
    name: Mapped[str] = mapped_column(String(200))
    norm_name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class KnowledgeItem(Base):
    """A unit of organizational knowledge extracted from a passage."""
    __tablename__ = "knowledge_items"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    page_id: Mapped[Optional[str]] = mapped_column(ForeignKey("pages.id", ondelete="CASCADE"), nullable=True)
    # decision | action_item | issue | solution | event | fact | risk | lesson
    kind: Mapped[str] = mapped_column(String(16), index=True)
    title: Mapped[str] = mapped_column(String(300))
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    rationale: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # the "why" behind decisions
    evidence: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # short verbatim quote
    occurred_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)  # open | done | superseded ...
    owner_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)  # assignee / decider
    due_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    embedding: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    embedding_model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ItemEntity(Base):
    __tablename__ = "item_entities"
    item_id: Mapped[str] = mapped_column(ForeignKey("knowledge_items.id", ondelete="CASCADE"), primary_key=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


class ItemLink(Base):
    """Relationship between two knowledge items (memory evolution / conflicts / discovery)."""
    __tablename__ = "item_links"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    src_item_id: Mapped[str] = mapped_column(ForeignKey("knowledge_items.id", ondelete="CASCADE"), index=True)
    dst_item_id: Mapped[str] = mapped_column(ForeignKey("knowledge_items.id", ondelete="CASCADE"), index=True)
    # similar | solves | updates | contradicts | repeats
    relation: Mapped[str] = mapped_column(String(16))
    explanation: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Discovery(Base):
    """Proactively surfaced knowledge: a new item connected to an older, possibly forgotten one."""
    __tablename__ = "discoveries"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    link_id: Mapped[str] = mapped_column(ForeignKey("item_links.id", ondelete="CASCADE"), unique=True)
    trigger_document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    headline: Mapped[str] = mapped_column(String(300))
    explanation: Mapped[str] = mapped_column(Text)
    dismissed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="New conversation")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    messages: Mapped[list["Message"]] = relationship(cascade="all, delete-orphan", passive_deletes=True,
                                                     order_by="Message.created_at")


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))  # user | assistant
    content: Mapped[str] = mapped_column(Text)
    citations: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    tool_calls: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)  # [{tool, args, rows/ok}]
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="done")  # processing | done | failed
    engine: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)  # gemini | haystack
    model: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserSettings(Base):
    """Per-user engine choices made in the UI."""
    __tablename__ = "user_settings"
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    ai_engine: Mapped[str] = mapped_column(String(16), default="gemini")  # gemini | haystack (Ollama + Whisper)
    ocr_engine: Mapped[str] = mapped_column(String(16), default="gemini")  # tesseract | gemini (Tesseract + Gemini vision)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class GmailAccount(Base):
    __tablename__ = "gmail_accounts"
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    email: Mapped[Optional[str]] = mapped_column(String(320), nullable=True)
    refresh_token_enc: Mapped[bytes] = mapped_column(LargeBinary)  # Fernet-encrypted
    last_sync_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Job(Base):
    """Durable job record. Workers claim rows atomically; retries use exponential backoff."""
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_due", "status", "run_after"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(32))  # extract | suggest | transcribe | knowledge | gmail_sync
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True)
    document_id: Mapped[Optional[str]] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True,
                                                       nullable=True)
    page_id: Mapped[Optional[str]] = mapped_column(ForeignKey("pages.id", ondelete="CASCADE"), nullable=True)
    owner_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)  # for jobs without a document
    payload: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=4)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    locked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class LLMUsage(Base):
    """Token accounting per AI call. Holds no document content."""
    __tablename__ = "llm_usage"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True)
    purpose: Mapped[str] = mapped_column(String(32), default="ocr_correction")
    model: Mapped[str] = mapped_column(String(128))
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    success: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
