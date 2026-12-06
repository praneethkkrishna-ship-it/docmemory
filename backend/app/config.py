"""Application configuration.

All settings come from environment variables (or a local .env file in dev).
Secrets (GEMINI_API_KEY, JWT_SECRET, DATABASE_URL) are held as SecretStr so they
are never rendered by repr()/logging, and are never sent to the frontend.
"""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal, Optional

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

INSECURE_DEV_SECRET = "dev-insecure-change-me"


class Settings(BaseSettings):
    # Reads ../.env (repo root) then ./.env; DOCMEMORY_ENV_FILE overrides (tests set it to "none").
    model_config = SettingsConfigDict(
        env_file=(None if os.environ.get("DOCMEMORY_ENV_FILE") == "none"
                  else os.environ.get("DOCMEMORY_ENV_FILE") or ("../.env", ".env")),
        extra="ignore", env_ignore_empty=True)

    # --- runtime ---
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"

    # --- database ---
    database_url: SecretStr = SecretStr("postgresql+psycopg://docmemory:docmemory@localhost:5432/docmemory")

    # --- auth ---
    jwt_secret: SecretStr = SecretStr(INSECURE_DEV_SECRET)
    jwt_ttl_minutes: int = 60 * 12
    allow_registration: bool = True  # set false on public deployments; create users with `python -m app.manage`
    login_max_failures: int = 5  # wrong passwords before an account is locked
    login_lock_minutes: int = 15
    login_max_failures_per_ip: int = 20  # per LOGIN_LOCK_MINUTES window
    max_signups_per_hour: int = 30  # all new accounts together (password and Google); stops sign-up floods

    # --- storage ---
    storage_backend: Literal["local", "gcs"] = "local"
    local_storage_dir: str = "./data/storage"
    gcs_bucket: Optional[str] = None

    # --- upload limits ---
    max_upload_mb: int = 20
    max_pages_per_document: int = 20
    max_image_pixels: int = 40_000_000  # guards against decompression bombs
    pdf_render_dpi: int = 200
    min_embedded_chars_per_page: int = 25  # below this a PDF page is treated as scanned -> OCR

    # --- OCR ---
    ocr_engine: Literal["tesseract", "none"] = "tesseract"
    tesseract_lang: str = "eng"
    tesseract_cmd: Optional[str] = None

    # --- AI ---
    # DEMO_MODE=true replaces Gemini with a clearly-labelled pass-through suggester.
    # It is never enabled implicitly: with DEMO_MODE=false and no key, AI steps FAIL visibly.
    demo_mode: bool = False
    gemini_api_key: Optional[SecretStr] = None
    gemini_model: Optional[str] = None
    gemini_timeout_s: int = 180
    # Gemini 3 "thinking" depth for extraction/transcription calls (minimal|low|medium|high); empty = model default.
    # Low keeps structured extraction fast; the Q&A agent always uses the model default.
    gemini_thinking_level: Optional[str] = "low"
    gemini_max_output_tokens: int = 4096
    # Optional pricing (USD per 1M tokens). Leave empty to report cost as "unknown"
    # rather than inventing numbers. Copy current values from Google's pricing page.
    gemini_input_usd_per_mtok: Optional[float] = None
    gemini_output_usd_per_mtok: Optional[float] = None

    # --- Echo memory ---
    gemini_agent_model: Optional[str] = None  # Q&A model; defaults to GEMINI_MODEL
    embedding_model: str = "gemini-embedding-001"
    embedding_dims: int = 768
    index_unreviewed_text: bool = True  # index extracted/AI text before human approval (marked as such)
    knowledge_max_chars_per_call: int = 30_000
    discovery_min_similarity: float = 0.62
    discovery_max_candidates: int = 3
    max_media_mb: int = 200  # meeting recordings
    max_children_per_mailbox: int = 200
    max_sheet_rows: int = 20_000
    agent_max_steps: int = 8
    sql_row_limit: int = 200
    sql_timeout_ms: int = 5000

    # --- engine selection (users can switch in the UI; these are the defaults for new users) ---
    default_ai_engine: Literal["gemini", "haystack"] = "gemini"
    default_ocr_engine: Literal["tesseract", "gemini"] = "gemini"

    # --- Haystack engine: local LLM + embeddings via Ollama, local speech-to-text via faster-whisper ---
    ollama_url: str = "http://localhost:11434"
    ollama_chat_model: str = "qwen3.5:2b"  # must support tool calling (e.g. qwen3.5, qwen2.5, llama3.1)
    ollama_embed_model: str = "nomic-embed-text"
    ollama_timeout_s: int = 600  # CPU inference is slow
    ollama_num_ctx: int = 16384
    ollama_max_parallel: int = 1  # concurrent requests to Ollama (raise on GPU hosts with OLLAMA_NUM_PARALLEL)
    whisper_model: str = "base"  # tiny | base | small | medium | large-v3 (downloaded on first use)
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"

    # --- Gmail (OAuth 2.0; an API key cannot read a mailbox) ---
    google_oauth_client_id: Optional[str] = None
    # "Continue with Google" sign-in: OAuth client IDs whose Google ID tokens are accepted (comma-separated).
    # Empty = the Gmail OAuth client above. Only existing Echo accounts can sign in this way.
    google_signin_client_ids: Optional[str] = None
    google_oauth_client_secret: Optional[SecretStr] = None
    google_oauth_redirect_uri: str = "http://localhost:8000/api/gmail/callback"
    token_encryption_key: Optional[SecretStr] = None  # Fernet key for stored refresh tokens
    frontend_url: str = "http://localhost:8000"
    gmail_default_query: str = "newer_than:365d -category:promotions -category:social"
    gmail_max_messages: int = 50
    gmail_auto_sync_minutes: int = 5  # check connected mailboxes for new mail this often; 0 = off

    # --- cost control ---
    max_ai_pages_per_document: int = 20
    max_tokens_per_document: int = 200_000
    max_tokens_per_user_per_day: int = 1_000_000

    # --- jobs ---
    run_worker: bool = True
    worker_poll_seconds: float = 2.0
    job_max_attempts: int = 4
    job_timeout_s: int = 1800  # knowledge extraction of a long source makes several Gemini calls
    worker_concurrency: int = 4  # extraction, OCR, transcription, Gmail sync
    worker_llm_concurrency: int = 2  # knowledge / answer / AI-correction jobs (separate lane, cannot starve the above)
    job_backoff_base_s: float = 5.0
    job_backoff_max_s: float = 300.0

    # --- web ---
    cors_origins: str = "http://localhost:5173"
    frontend_dist: Optional[str] = None  # serve built React app from here if set

    @model_validator(mode="after")
    def _check_production(self) -> "Settings":
        if self.environment == "production":
            if self.jwt_secret.get_secret_value() == INSECURE_DEV_SECRET:
                raise ValueError("JWT_SECRET must be set in production")
            if self.storage_backend == "gcs" and not self.gcs_bucket:
                raise ValueError("GCS_BUCKET is required when STORAGE_BACKEND=gcs")
        return self

    # ---- derived helpers ----
    @property
    def gemini_configured(self) -> bool:
        return bool(self.gemini_api_key and self.gemini_api_key.get_secret_value() and self.gemini_model)

    @property
    def ai_mode(self) -> str:
        if self.demo_mode:
            return "demo"
        return "gemini" if self.gemini_configured else "unconfigured"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def max_media_bytes(self) -> int:
        return self.max_media_mb * 1024 * 1024

    @property
    def agent_model(self) -> Optional[str]:
        return self.gemini_agent_model or self.gemini_model

    @property
    def google_signin_audiences(self) -> list[str]:
        raw = self.google_signin_client_ids or self.google_oauth_client_id or ""
        return [c.strip() for c in raw.split(",") if c.strip()]

    @property
    def gmail_configured(self) -> bool:
        return bool(self.google_oauth_client_id and self.google_oauth_client_secret and self.token_encryption_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
