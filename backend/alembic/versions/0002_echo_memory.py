"""Echo organizational memory: source kinds, knowledge graph, datasets, chat, Gmail,
and the read-only `echo` schema that Gemini queries.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-05
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)
OWNER = "current_setting('echo.owner_id', true)"  # NULL when unset -> views return nothing

VIEWS = {
    "sources": f"""
        SELECT d.id, d.parent_id, COALESCE(d.title, d.filename) AS title, d.filename, d.kind, d.source_type,
               d.occurred_at, d.created_at, d.summary, d.page_count, d.status,
               d.meta->>'from' AS email_from, d.meta->>'to' AS email_to, d.meta->>'subject' AS email_subject,
               (d.meta->>'duration_s')::float AS duration_s
        FROM documents d WHERE d.owner_id = {OWNER}""",
    "passages": f"""
        SELECT p.id, p.document_id AS source_id, p.page_number, p.label,
               COALESCE(p.approved_text, p.ai_text, p.raw_text) AS text,
               CASE WHEN p.approved_text IS NOT NULL THEN 'approved'
                    WHEN p.ai_text IS NOT NULL THEN 'ai_corrected' ELSE 'extracted' END AS review_state,
               p.start_s, p.end_s
        FROM pages p JOIN documents d ON d.id = p.document_id WHERE d.owner_id = {OWNER}""",
    "knowledge_items": f"""
        SELECT k.id, k.document_id AS source_id, k.page_id AS passage_id, k.kind, k.title, k.detail,
               k.rationale, k.evidence, k.occurred_on, k.status, k.owner_name, k.due_on, k.created_at
        FROM knowledge_items k WHERE k.owner_id = {OWNER}""",
    "entities": f"SELECT e.id, e.type, e.name FROM entities e WHERE e.owner_id = {OWNER}",
    "item_entities": f"""
        SELECT ie.item_id, ie.entity_id, ie.role
        FROM item_entities ie JOIN knowledge_items k ON k.id = ie.item_id WHERE k.owner_id = {OWNER}""",
    "item_links": f"""
        SELECT l.id, l.src_item_id, l.dst_item_id, l.relation, l.explanation, l.score, l.created_at
        FROM item_links l WHERE l.owner_id = {OWNER}""",
    "datasets": f"""
        SELECT ds.id, ds.document_id AS source_id, ds.page_id AS passage_id, ds.sheet_name, ds.columns, ds.row_count
        FROM datasets ds WHERE ds.owner_id = {OWNER}""",
    "dataset_rows": f"""
        SELECT r.dataset_id, r.row_number, r.data
        FROM dataset_rows r JOIN datasets ds ON ds.id = r.dataset_id WHERE ds.owner_id = {OWNER}""",
}


def upgrade() -> None:
    # ---- sources ----
    op.add_column("documents", sa.Column("parent_id", sa.String(36),
                                         sa.ForeignKey("documents.id", ondelete="CASCADE")))
    op.add_column("documents", sa.Column("title", sa.String(500)))
    op.add_column("documents", sa.Column("kind", sa.String(16), nullable=False, server_default="pdf"))
    op.add_column("documents", sa.Column("source_type", sa.String(16), nullable=False, server_default="upload"))
    op.add_column("documents", sa.Column("meta", sa.JSON))
    op.add_column("documents", sa.Column("occurred_at", TS))
    op.add_column("documents", sa.Column("external_id", sa.String(300)))
    op.add_column("documents", sa.Column("summary", sa.Text))
    op.add_column("documents", sa.Column("knowledge_status", sa.String(16), nullable=False, server_default="pending"))
    op.add_column("documents", sa.Column("knowledge_error", sa.Text))
    op.alter_column("documents", "mime_type", type_=sa.String(128))
    op.execute("UPDATE documents SET kind = CASE WHEN mime_type = 'application/pdf' THEN 'pdf' ELSE 'image' END")
    op.create_index("ix_documents_parent_id", "documents", ["parent_id"])
    op.create_index("uq_documents_external", "documents", ["owner_id", "source_type", "external_id"], unique=True,
                    postgresql_where=sa.text("external_id IS NOT NULL"))

    # ---- passages ----
    op.add_column("pages", sa.Column("label", sa.String(200)))
    op.add_column("pages", sa.Column("start_s", sa.Float))
    op.add_column("pages", sa.Column("end_s", sa.Float))

    # ---- search ----
    op.add_column("search_entries", sa.Column("review_state", sa.String(16), nullable=False,
                                              server_default="approved"))
    op.add_column("search_entries", sa.Column("embedding", sa.LargeBinary))

    # ---- jobs / usage ----
    op.alter_column("jobs", "document_id", nullable=True)
    op.add_column("jobs", sa.Column("owner_id", sa.String(36)))
    op.add_column("jobs", sa.Column("payload", sa.JSON))
    op.add_column("llm_usage", sa.Column("purpose", sa.String(32), nullable=False, server_default="ocr_correction"))

    # ---- structured data ----
    op.create_table(
        "datasets",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), nullable=False, index=True),
        sa.Column("document_id", sa.String(36), sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False,
                  index=True),
        sa.Column("page_id", sa.String(36), sa.ForeignKey("pages.id", ondelete="CASCADE")),
        sa.Column("sheet_name", sa.String(200), nullable=False),
        sa.Column("columns", sa.JSON, nullable=False),
        sa.Column("row_count", sa.Integer, nullable=False, server_default="0"),
    )
    op.create_table(
        "dataset_rows",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("dataset_id", sa.String(36), sa.ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False,
                  index=True),
        sa.Column("row_number", sa.Integer, nullable=False),
        sa.Column("data", JSONB, nullable=False),
    )

    # ---- knowledge graph ----
    op.create_table(
        "entities",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), nullable=False, index=True),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("norm_name", sa.String(200), nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("owner_id", "type", "norm_name", name="uq_entity"),
    )
    op.create_table(
        "knowledge_items",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), nullable=False, index=True),
        sa.Column("document_id", sa.String(36), sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False,
                  index=True),
        sa.Column("page_id", sa.String(36), sa.ForeignKey("pages.id", ondelete="CASCADE")),
        sa.Column("kind", sa.String(16), nullable=False, index=True),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("detail", sa.Text),
        sa.Column("rationale", sa.Text),
        sa.Column("evidence", sa.Text),
        sa.Column("occurred_on", sa.Date),
        sa.Column("status", sa.String(32)),
        sa.Column("owner_name", sa.String(200)),
        sa.Column("due_on", sa.Date),
        sa.Column("embedding", sa.LargeBinary),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "item_entities",
        sa.Column("item_id", sa.String(36), sa.ForeignKey("knowledge_items.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("entity_id", sa.String(36), sa.ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("role", sa.String(32)),
    )
    op.create_index("ix_item_entities_entity", "item_entities", ["entity_id"])
    op.create_table(
        "item_links",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), nullable=False, index=True),
        sa.Column("src_item_id", sa.String(36), sa.ForeignKey("knowledge_items.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("dst_item_id", sa.String(36), sa.ForeignKey("knowledge_items.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("relation", sa.String(16), nullable=False),
        sa.Column("explanation", sa.Text),
        sa.Column("score", sa.Float),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "discoveries",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), nullable=False, index=True),
        sa.Column("link_id", sa.String(36), sa.ForeignKey("item_links.id", ondelete="CASCADE"), nullable=False,
                  unique=True),
        sa.Column("trigger_document_id", sa.String(36), sa.ForeignKey("documents.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("headline", sa.String(300), nullable=False),
        sa.Column("explanation", sa.Text, nullable=False),
        sa.Column("dismissed", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now(), index=True),
    )

    # ---- conversation ----
    op.create_table(
        "conversations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
                  index=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "messages",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("conversations.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("citations", sa.JSON),
        sa.Column("tool_calls", sa.JSON),
        sa.Column("error", sa.Text),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "gmail_accounts",
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("email", sa.String(320)),
        sa.Column("refresh_token_enc", sa.LargeBinary, nullable=False),
        sa.Column("last_sync_at", TS),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
    )

    # ---- read-only query surface for Gemini ----
    op.execute("CREATE SCHEMA IF NOT EXISTS echo")
    for name, sql in VIEWS.items():
        op.execute(f"CREATE OR REPLACE VIEW echo.{name} WITH (security_barrier) AS {sql}")
    op.execute("""
        DO $$ BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'echo_reader') THEN
            CREATE ROLE echo_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
          END IF;
        END $$""")
    op.execute("GRANT USAGE ON SCHEMA echo TO echo_reader")
    op.execute("GRANT SELECT ON ALL TABLES IN SCHEMA echo TO echo_reader")
    op.execute("REVOKE ALL ON SCHEMA public FROM echo_reader")
    op.execute("DO $$ BEGIN EXECUTE format('GRANT echo_reader TO %I', current_user); END $$")
    # Best effort: stop the reader role from rewriting its own owner scope. (Not permitted on some
    # managed databases; app.agent also rejects such SQL before it runs.)
    op.execute("""
        DO $$ BEGIN
          REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) FROM PUBLIC;
          GRANT EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) TO CURRENT_USER;
        EXCEPTION WHEN insufficient_privilege THEN NULL;
        END $$""")


def downgrade() -> None:
    op.execute("DROP SCHEMA IF EXISTS echo CASCADE")
    for t in ("gmail_accounts", "messages", "conversations", "discoveries", "item_links", "item_entities",
              "knowledge_items", "entities", "dataset_rows", "datasets"):
        op.drop_table(t)
    op.drop_column("llm_usage", "purpose")
    for c in ("payload", "owner_id"):
        op.drop_column("jobs", c)
    for c in ("embedding", "review_state"):
        op.drop_column("search_entries", c)
    for c in ("end_s", "start_s", "label"):
        op.drop_column("pages", c)
    op.drop_index("uq_documents_external", "documents")
    op.drop_index("ix_documents_parent_id", "documents")
    for c in ("knowledge_error", "knowledge_status", "summary", "external_id", "occurred_at", "meta", "source_type",
              "kind", "title", "parent_id"):
        op.drop_column("documents", c)
