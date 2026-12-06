"""Test setup.

* Requires PostgreSQL (TEST_DATABASE_URL); the schema is created with Alembic.
  Echo relies on PostgreSQL features (tsvector, JSONB, roles/views for the SQL sandbox).
Gemini is NEVER called by default tests: an explicit FakeSuggester is injected and
labelled as such. tests/test_live_gemini.py calls the real API only when opted in.
"""
from __future__ import annotations

import io
import os
import shutil
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="docmemory-test-")
os.environ["DOCMEMORY_ENV_FILE"] = "none"  # never pick up a developer's .env (e.g. a real Gemini key)
# Keep real credentials aside for the opt-in live test only; every other test sees them blanked.
LIVE_GEMINI_KEY = os.environ.get("GEMINI_API_KEY")
LIVE_GEMINI_MODEL = os.environ.get("GEMINI_MODEL")
os.environ.update({
    "ENVIRONMENT": "test",
    "RUN_WORKER": "false",
    "LOCAL_STORAGE_DIR": str(Path(_TMP) / "storage"),
    "DEMO_MODE": "false",
    "GEMINI_API_KEY": "",
    "GEMINI_MODEL": "",
    "JWT_SECRET": "test-secret-not-for-production",
    "JOB_BACKOFF_BASE_S": "0.01",
    "JOB_TIMEOUT_S": "10",
    "GEMINI_INPUT_USD_PER_MTOK": "",
    "GEMINI_OUTPUT_USD_PER_MTOK": "",
})
PG_URL = os.environ.get("TEST_DATABASE_URL")

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import db as dbmod, jobs, llm, services, storage  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.llm import AIError, SuggestionResult  # noqa: E402


class FakeSuggester:
    """Explicit test double for Gemini. Fixes 'teh'->'the', can be told to fail."""
    model_name = "fake-test-model"
    is_demo = False

    def __init__(self, fail_times: int = 0, retryable: bool = True, tokens: int = 100):
        self.calls = 0
        self.fail_times = fail_times
        self.retryable = retryable
        self.tokens = tokens
        self.last_prompt_text = None

    def suggest(self, image_png, raw_text, raw_source):
        self.calls += 1
        self.last_prompt_text = raw_text
        assert image_png.startswith(b"\x89PNG"), "page image must be sent with the text"
        if self.calls <= self.fail_times:
            raise AIError("Gemini API error 503: UNAVAILABLE", self.retryable)
        return SuggestionResult(corrected_text=raw_text.replace("teh", "the").replace("Teh", "The"), summary="A test page.",
                                tags=["test", "invoice"], model=self.model_name, prompt_tokens=self.tokens - 20,
                                output_tokens=20, total_tokens=self.tokens, latency_ms=5)


@pytest.fixture(autouse=True)
def fresh_env(tmp_path):
    get_settings.cache_clear()
    storage.set_storage(None)
    llm.set_suggester(None)
    if not PG_URL:
        pytest.skip("TEST_DATABASE_URL (PostgreSQL) is required")
    engine = dbmod.init_engine(PG_URL)
    from alembic import command
    from alembic.config import Config
    os.environ["DATABASE_URL"] = PG_URL
    get_settings.cache_clear()
    cfg = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).parents[1] / "alembic"))
    command.upgrade(cfg, "head")
    with engine.begin() as c:
        c.execute(text("TRUNCATE llm_usage, jobs, search_entries, pages, documents, users, entities, knowledge_items, "
                       "item_entities, item_links, discoveries, datasets, dataset_rows, conversations, messages, "
                       "gmail_accounts CASCADE"))
    storage_dir = tmp_path / "storage"
    os.environ["LOCAL_STORAGE_DIR"] = str(storage_dir)
    get_settings.cache_clear()
    services.register_handlers()
    from app.security import ip_throttle
    ip_throttle.reset()
    from app.security import signup_limit
    signup_limit.reset()
    yield
    llm.set_suggester(None)
    from app import ai
    ai.set_ai(None)
    engine.dispose()


@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        yield c


def register(client, email="alice@example.com", password="correct-horse-1"):
    r = client.post("/api/auth/register", json={"email": email, "password": password})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def make_pdf(pages: list[str]) -> bytes:
    from fpdf import FPDF
    pdf = FPDF()
    pdf.set_font("Helvetica", size=12)
    for body in pages:
        pdf.add_page()
        pdf.multi_cell(0, 8, body)
    return bytes(pdf.output())


def make_png(text_: str = "", size=(400, 200)) -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size, "white")
    ImageDraw.Draw(img).text((10, 10), text_, fill="black")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TMP, ignore_errors=True)
