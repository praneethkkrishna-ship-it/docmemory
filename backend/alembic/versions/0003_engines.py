"""Selectable engines: per-user AI engine (Gemini | Haystack/Ollama) and OCR engine (Tesseract | Gemini),
background chat sessions, and per-model embeddings.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-06
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_settings",
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("ai_engine", sa.String(16), nullable=False, server_default="gemini"),
        sa.Column("ocr_engine", sa.String(16), nullable=False, server_default="gemini"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    for table in ("search_entries", "knowledge_items"):
        op.add_column(table, sa.Column("embedding_model", sa.String(100), nullable=True))
        op.execute(f"UPDATE {table} SET embedding_model = 'gemini-embedding-001' WHERE embedding IS NOT NULL")
    op.add_column("messages", sa.Column("status", sa.String(16), nullable=False, server_default="done"))
    op.add_column("messages", sa.Column("engine", sa.String(16), nullable=True))
    op.add_column("messages", sa.Column("model", sa.String(128), nullable=True))


def downgrade() -> None:
    for c in ("model", "engine", "status"):
        op.drop_column("messages", c)
    for table in ("knowledge_items", "search_entries"):
        op.drop_column(table, "embedding_model")
    op.drop_table("user_settings")
