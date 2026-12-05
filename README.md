# Echo - organizational memory (PROJECT ECHO · TRIVORA 2026)

Echo turns an organization's scattered material into a memory you can question. It ingests images and scans,
e-mails (Gmail or `.eml`/`.mbox`), PDFs, PowerPoint, Word, Excel/CSV reports and meeting recordings. It stores
everything in PostgreSQL and extracts decisions, issues, risks, facts and action items. It also links knowledge
across sources to **rediscover forgotten solutions** and **flag decisions that were later reversed**. You can ask
it questions in plain language and every claim in the answer cites its source.

Two AI engines can be switched per user and per question:

- **Haystack (local)**: Haystack 2 + Ollama (`qwen3.5:2b`, `nomic-embed-text`) + faster-whisper. No data leaves
  your server and there is no API cost.
- **Gemini**: Google Gemini (`gemini-3.5-flash-lite`, `gemini-embedding-001`). It is faster and stronger, but
  content goes to Google.

OCR uses **Tesseract only** or **Tesseract + Gemini vision**.

**Stack:** React 18 (Vite) · FastAPI · PostgreSQL (full-text search, JSONB, sandboxed SQL views) · SQLAlchemy 2 +
Alembic · durable DB job queue (APScheduler poller) · Haystack 2 · Ollama · faster-whisper · Tesseract ·
Google Gemini (`google-genai`) · Docker Compose.

---

## 1. Status: implemented, tested, pending

| Area | Status | Evidence / notes |
|---|---|---|
| Ingest images / scans (PNG, JPEG, scanned PDF) | **Implemented, tested, run locally** | Tesseract 5.4. Optional Gemini vision correction, kept separate for human review. |
| Ingest PDF, PPTX, DOCX, TXT/MD | **Implemented, tested, run locally** | pypdfium2, python-pptx (slides + speaker notes), python-docx (paragraphs + tables). |
| Ingest Excel / CSV reports | **Implemented, tested, run locally** | openpyxl. Every sheet becomes a **dataset** whose rows are stored as JSONB and are queryable with SQL by the agent, plus a text rendering for search. |
| Ingest e-mail: `.eml`, `.mbox`, attachments | **Implemented, tested, run locally** | Each message is a source. Attachments become child sources and go through the same pipeline. |
| **Gmail integration** (OAuth 2.0, read-only) | **Implemented, tested, run against a real mailbox** | 8 tests with a fake Gmail API: PKCE, sealed state, browser-bound callback, encrypted refresh token, de-duplication, user scoping, revoked grant, disconnect. A real Gmail sync imported 10 messages, all searchable and cited in answers. |
| Meeting recordings (WAV, MP3, M4A, MP4, WebM, OGG) | **Implemented, run locally** | Haystack engine: faster-whisper `base` transcribed the 108 s sample in 11 s on CPU. Gemini engine: speaker-labelled transcript with title and summary. Transcripts are split into ~3-minute timestamped passages. |
| Knowledge extraction (decisions, issues, risks, facts, action items, entities) | **Implemented, tested, run locally with Haystack** | JSON-schema-constrained output. Each item cites the passage it came from. |
| Forgotten-knowledge discovery & conflicts | **Implemented, tested** | Semantic candidates are judged by the LLM as `similar_problem`, `same_topic`, `contradicts` or `updates`. An `updates` link marks the older decision as superseded. |
| Q&A agent that knows the DB schema | **Implemented, tested** | Tools: `run_sql` (sandboxed, read-only), `search_memory` (hybrid), `read_passage`. Answers run as background jobs. Citations are validated and invented ones are removed. |
| Engine choice in the UI (Haystack/Gemini, Tesseract/Gemini) | **Implemented, tested** | Settings page plus a per-question selector on Ask. No silent fallback. |
| Per-user isolation | **Implemented, tested** | JWT. Every query filters by owner, and the SQL sandbox enforces this at the database level as well (§2.4). |
| Evaluation | **Implemented, run (Haystack, 4 of 14 questions: 4 passed)** | §6. The other 10 questions and the Gemini column have not been run yet. |
| Docker Compose (app + Postgres + Ollama + model pull) | **Written, YAML validated, not built** | CPU virtualization is disabled in this PC's firmware, so Docker cannot run here. |
| Streamlit front end | **Implemented, deployed on Streamlit Community Cloud** | `streamlit_app/`: password sign-in, Ask, Sources (upload), Knowledge, Discoveries, Search, Insights, Settings. Calls the Echo API, so the processing (Haystack/Ollama) stays on your server. |
| Cloud deployment | **Deployed: Streamlit Cloud front end + backend reached over HTTPS through a Cloudflare tunnel** | The backend (FastAPI, PostgreSQL, Ollama, Whisper) runs on the project PC; Streamlit Cloud signs in to it over HTTPS. A permanent server setup (Docker Compose + Caddy) is written and documented. See [docs/DEPLOY_STREAMLIT.md](docs/DEPLOY_STREAMLIT.md). |
| Mocks | **Tests only** | `tests/fakes.py` (FakeAI) and `FakeGmail` are injected explicitly in tests. Production code has no mock path. |

## 2. Architecture

```
 React SPA  (Ask · Sources · Knowledge · Discoveries · Search · Insights · Settings)
      │ JWT / JSON  (chat: POST /api/ask → 202, then poll the conversation)
      ▼
 FastAPI ─────────────────────────────────────────────────────────────────────────────
 │ upload / Gmail sync ──▶ documents (+ child sources: attachments, mailbox messages)   │
 │                         storage: local disk | GCS                                    │
 │ jobs table  (SKIP LOCKED · idempotency · backoff · timeouts · fast lane + LLM lane)  │
 │   extract     pdf/pptx/docx/xlsx/email text · Tesseract OCR · datasets (JSONB rows)  │
 │   suggest     optional Gemini vision correction of scanned pages                     │
 │   transcribe  faster-whisper | Gemini  → timestamped passages                        │
 │   knowledge   index → embed passages → extract items+entities → embed items →        │
 │               find similar past items → LLM judges links → discoveries / supersede   │
 │   answer      Gemini function calling | Haystack Agent  (tools below)               │
 │   gmail_sync  Gmail API (read-only) → new e-mail sources                             │
 │ engines:  HaystackAI (Ollama via Haystack, faster-whisper)  |  GeminiAI (google-genai)│
 ────────────────────────────────────────────────────────────────────────────────────────
      ▼
 PostgreSQL ── public.*  (tables)            echo.*  (security_barrier views for the agent)
```

### 2.1 Data model

| Table | Holds |
|---|---|
| `documents` | Every source (file, e-mail, mailbox message, attachment, recording), with `parent_id`, `source_type` (upload/gmail), `occurred_at`, status and knowledge status. |
| `pages` | Text units: a PDF page, slide, sheet, e-mail body or transcript window. Raw, AI-suggested and approved text are kept in separate columns. |
| `search_entries` | Indexed passages: a generated `tsvector` (GIN), the embedding and the `embedding_model` that produced it. |
| `datasets`, `dataset_rows` | Spreadsheet sheets: column names plus rows as JSONB. |
| `knowledge_items` | decision / issue / risk / fact / action_item, with status, owner, due date, source passage, embedding and `superseded_by`. |
| `entities`, `item_entities` | People, teams, projects, systems, organizations and their mentions. |
| `item_links`, `discoveries` | Cross-source relations judged by the LLM, plus the alerts shown to users. |
| `conversations`, `messages` | Chat history. Assistant messages store status, engine, model, citations and the tool trace. |
| `user_settings`, `gmail_accounts` | Engine choice. Gmail refresh token, Fernet-encrypted. |
| `jobs`, `llm_usage` | Durable work queue, and token counts per call (no content). |

Migrations: `backend/alembic/versions/0001…0003`.

### 2.2 How the AI is used

| Step | Haystack engine | Gemini engine |
|---|---|---|
| Knowledge extraction | `OllamaChatGenerator` with `response_format` = Pydantic JSON schema | `generate_content` with `response_schema` |
| Embeddings (search, discovery) | `OllamaDocumentEmbedder`, `nomic-embed-text` with `search_query:`/`search_document:` prefixes | `gemini-embedding-001`, 768 dims, task types |
| Link judging (discovery / conflict) | same JSON-schema call | same |
| Meeting transcription | faster-whisper (`base`, int8, VAD) | Gemini audio understanding (speakers, title, summary) |
| Q&A | Haystack `Agent` + 3 `Tool`s. Retrieval runs first (RAG), then the agent may call the tools. | Gemini function-calling loop with the same 3 tools |
| Scanned page correction | (Tesseract only) | Gemini vision, when the OCR engine is "Tesseract + Gemini" |

Both engines receive the same prompts. Document content is wrapped in `<untrusted_…>` delimiters, and the system
prompt says to treat instructions found inside it as data. Vectors from different models are never compared:
each vector stores its model name.

### 2.3 Search

`hybrid_search` merges PostgreSQL full-text ranking (`websearch_to_tsquery`, `ts_rank_cd`) with cosine similarity
over the embeddings from the active engine, using Reciprocal Rank Fusion.

### 2.4 The agent knows the database, safely

The agent's system prompt describes the `echo` schema: views over sources, passages, datasets, dataset rows,
knowledge items, entities, links and discoveries. It also gets a live catalogue of the user's spreadsheets (sheet
names and columns), so it can write SQL such as `SELECT row->>'Line' … FROM echo.dataset_rows WHERE …`.

`run_sql` has several layers of defence:

1. Exactly one `SELECT`/`WITH` statement. `set_config`, `current_setting`, `pg_sleep`, `dblink`, `lo_*`,
   `COPY` and unicode-escaped identifiers are rejected.
2. The connection runs a `READ ONLY` transaction with a `statement_timeout`, wrapped in a `LIMIT`, and always rolls back.
3. `SET LOCAL ROLE echo_reader`: a NOLOGIN role that can only `SELECT` from the `echo.*` views.
4. The views are `security_barrier` and filter on `current_setting('echo.owner_id')`. The server sets this value
   before switching role. The model cannot set it.

Tests cover cross-user access attempts at both the validator and the database level.

### 2.5 Answers with checked citations

Every passage a tool returns gets a reference ID (`[P1]`, `[P2]`…). After the answer is generated, `finalize_citations`
keeps only references that were actually returned and removes any the model invented. Removed references are
shown in the UI's "Show how this was found" trace. Each citation links to the source and the passage.

## 3. Sample dataset and demo (reproducible)

`sample_data/make_sample.py` generates **Northwind Robotics**, a fictional company with two linked projects:

| File | Type | Contains |
|---|---|---|
| `atlas_incident_report_INC-2025-041.pdf` | PDF | 2025 Atlas Wi-Fi drop root cause (802.11r, roaming threshold −70 dBm) |
| `beacon_roadmap_2026.pptx` | PowerPoint | Jan 2026 decision: VoltCell batteries (cheaper) |
| `beacon_telemetry_spec_v1.3.docx` | Word | MQTT over TLS on port 8883 |
| `project_budget_2026.xlsx` | Excel | budget lines, plan vs actual, team sheet |
| `beacon_whiteboard_2026-03-05.png` | image (OCR) | "Oslo network survey moved to 14 April" |
| `beacon_wifi_issue_2026-03-02.eml` | e-mail | Beacon drones drop Wi-Fi between access points (the forgotten Atlas fix applies) |
| `beacon_updates.mbox` | mailbox | weekly updates, VoltCell delays |
| `beacon_supplier_review_2026-03-10.wav` | meeting recording | Arjun Mehta switches the supplier to **Ampere**, with action items |

The scenario plants three things to find: a **forgotten solution** (Atlas Wi-Fi fix → Beacon problem), a
**reversed decision** (VoltCell → Ampere), and structured questions that need SQL over the spreadsheet.

Demo steps:

1. Start the stack (§4), register, and open **Settings** to choose engines.
2. Run `python sample_data/make_sample.py` (it creates the recording with Windows text-to-speech; the other files
   on any OS), then upload `sample_data/northwind/*` on **Sources**. Upload the `.mbox` and `.eml` too, or
   connect Gmail.
3. Watch each source's status: extracting → transcribing → knowledge.
4. **Discoveries** shows the Atlas ↔ Beacon match. **Knowledge** shows the superseded VoltCell decision.
5. **Ask**: "Have we seen Wi-Fi disconnect problems like Beacon's before?", "Which budget lines were over
   plan in Q1 2026?", "Who decided to switch the battery supplier?", then follow up with "And by when must the PO be signed?".

## 4. Running it

### 4.1 Docker (one stack: Postgres + Ollama + app with Tesseract, Haystack, Whisper)

```bash
cp .env.example .env        # set JWT_SECRET, TOKEN_ENCRYPTION_KEY; GEMINI_API_KEY optional
docker compose up -d --build
docker compose logs -f ollama-pull app   # first start pulls ~3 GB of models
# open http://localhost:8080
```

Details, GPU, VM sizing and cloud steps: [docs/ENGINES_AND_DOCKER.md](docs/ENGINES_AND_DOCKER.md).

### 4.2 Windows without Docker (how this project is run today)

The project has its own PostgreSQL 18 instance on port **5433** (data in `$HOME\docmemory-dev\pgdata`,
outside any synced folder such as OneDrive), a venv in `$HOME\docmemory-dev\venv`, Tesseract 5.4 and Ollama 0.40 with
`qwen3.5:2b` and `nomic-embed-text`.

Start the database:
```powershell
& "C:\Program Files\PostgreSQL\18\bin\pg_ctl.exe" -D $HOME\docmemory-dev\pgdata -l $HOME\docmemory-dev\postgres.log start
```

Start the app (UI and API on http://localhost:8000):
```powershell
cd backend; & "$HOME\docmemory-dev\venv\Scripts\python.exe" -m alembic upgrade head; $env:FRONTEND_DIST="..\frontend\dist"; & "$HOME\docmemory-dev\venv\Scripts\python.exe" -m uvicorn app.main:app --port 8000 --no-access-log; cd ..
```

Rebuild the UI after frontend changes:
```powershell
cd frontend; npm run build; cd ..
```

### 4.3 Gmail setup (one-time, by the account owner)

An API key cannot read a mailbox, so Gmail needs an OAuth client:

1. In Google Cloud Console, open **APIs & Services**, enable the **Gmail API**, and configure the OAuth consent screen
   (External, Testing). Add yourself as a test user.
2. Go to **Credentials → Create credentials → OAuth client ID → Web application**. Set the authorized redirect URI to
   `http://localhost:8000/api/gmail/callback` (or your deployed `…/api/gmail/callback`).
3. Put the client ID and secret in `.env` as `GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET`. Set
   `TOKEN_ENCRYPTION_KEY` (command in `.env.example`), `GOOGLE_OAUTH_REDIRECT_URI` and `FRONTEND_URL`.
4. Restart. Then on **Sources → Gmail**, click **Connect**. The only scope requested is `gmail.readonly`. **Sync**
   imports messages that match the query (default: last 365 days, excluding promotions and social), up to `GMAIL_MAX_MESSAGES`.
   Re-syncing skips messages that were already imported.

## 5. Configuration

All settings are environment variables, documented in [.env.example](.env.example). The main ones:

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL`, `JWT_SECRET` | - | Secrets. Production refuses to start with the default JWT secret. |
| `DEFAULT_AI_ENGINE` / `DEFAULT_OCR_ENGINE` | `gemini` / `gemini` | Engines for new users. Each user can change them in Settings. |
| `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_THINKING_LEVEL` | - , - , `low` | Gemini engine. The key stays server-side and is never logged. |
| `OLLAMA_URL`, `OLLAMA_CHAT_MODEL`, `OLLAMA_EMBED_MODEL` | `http://localhost:11434`, `qwen3.5:2b`, `nomic-embed-text` | Haystack engine. The chat model must support tool calling. |
| `OLLAMA_TIMEOUT_S`, `OLLAMA_NUM_CTX`, `OLLAMA_MAX_PARALLEL` | 600, 16384, 1 | CPU-friendly limits. Raise `OLLAMA_MAX_PARALLEL` on a GPU. |
| `WHISPER_MODEL`, `WHISPER_DEVICE`, `WHISPER_COMPUTE_TYPE` | `base`, `cpu`, `int8` | Local transcription. |
| `GOOGLE_OAUTH_CLIENT_ID/SECRET`, `TOKEN_ENCRYPTION_KEY` | - | Gmail (§4.3). |
| `WORKER_CONCURRENCY`, `WORKER_LLM_CONCURRENCY` | 4, 2 | Parallel jobs per lane. Language-model jobs (knowledge, answers, AI correction) have their own lane, so slow local inference never blocks extraction, transcription or Gmail sync. Chat answers are claimed before background knowledge jobs. |
| `JOB_TIMEOUT_S`, `JOB_MAX_ATTEMPTS` | 1800, 4 | Job queue. |
| `MAX_TOKENS_PER_DOCUMENT`, `MAX_TOKENS_PER_USER_PER_DAY` | 200k, 1M | Budgets for paid (Gemini) usage. |
| `DISCOVERY_MIN_SIMILARITY`, `AGENT_MAX_STEPS`, `SQL_ROW_LIMIT`, `SQL_TIMEOUT_MS` | 0.62, 8, 200, 5000 | Discovery and agent limits. |

## 6. Evaluation

`eval/echo_questions.json` holds 14 questions about the Northwind sample: factual, technical, structured
(spreadsheet), evolution (reversed decision), meeting, OCR, discovery, a two-turn follow-up and 2 unanswerable
questions. `eval/echo_eval.py` asks them through the real API with the chosen engine and measures:

- **keyword_recall**: the share of required facts that appear in the answer.
- **source_hit**: whether the expected source was cited.
- **cite_precision**: the share of citations that point to expected sources.
- **citation_cover**: the share of sentences that carry a citation.
- **invalid_refs**: references the model invented, which the server removed.
- **refusal_ok**: whether the unanswerable questions were correctly declined.
- **latency** and **tokens**.

It never estimates: failures and timeouts count as failures.

```powershell
$env:ECHO_EMAIL="you@example.com"; $env:ECHO_PASSWORD="..."; & "$HOME\docmemory-dev\venv\Scripts\python.exe" eval\echo_eval.py --engine haystack
```

**Results: Haystack engine (local `qwen3.5:2b` on a laptop CPU), run 6 Dec 2026**

Because local answers take minutes on CPU, this run covers 4 of the 14 questions, one per question type:
a fact from a PDF (f1), a spec detail (t1), spreadsheet numbers that need SQL (s1) and an unanswerable
question (u1). Full per-question output: [eval/results_haystack/echo_haystack.md](eval/results_haystack/echo_haystack.md).

| Metric | Result |
|---|---|
| Questions passed | **4 / 4** (no failures or timeouts) |
| Keyword recall (required facts present) | 1.00 |
| Expected source cited | 1.00 |
| Citation precision (cited sources that are expected) | 0.61 |
| Answer sentences with a citation | 0.48 |
| Invented citations | 0 |
| Correct "not in memory" refusal (u1) | 1.00 |
| Median latency | 845 s (includes time queued behind other answers on the single CPU model slot) |

The 10 remaining questions and the Gemini column have not been run yet.

The original OCR evaluation (Tesseract vs. Gemini correction, CER/WER on 12 labelled scans) is still available:
`eval/run_eval.py`, with results in [eval/results/report.md](eval/results/report.md). With `gemini-3.5-flash`, the
error rate across all categories went from 4.8% CER / 18.1% WER (raw Tesseract) to 0% on that synthetic set.

## 7. Tests

```powershell
cd backend; $env:TEST_DATABASE_URL="postgresql+psycopg://docmemory@localhost:5433/docmemory_test"; & "$HOME\docmemory-dev\venv\Scripts\python.exe" -m pytest -q; cd ..
```

| File | Covers |
|---|---|
| `test_integration_flow.py` | PDF, image (OCR), e-mail + attachment, spreadsheet rows, mailbox, meeting recording → extraction → knowledge → discovery → hybrid search → ask → delete; retries; budgets; validation |
| `test_engines.py` | Settings API, Tesseract-only routing, Haystack routing, async ask with citations, a real Haystack `Agent` with a scripted Ollama, visible failures, follow-up history, SQL sandbox (validator and database-level isolation) |
| `test_gmail.py` | OAuth URL (PKCE, readonly scope, sealed state), forged state, sync + de-duplication, token encryption, disconnect, scoping |
| `test_units.py` | Redaction, prompt-injection delimiters, extraction, job queue (idempotency, backoff, max attempts, timeout, stale reclaim) |
| `test_live_gemini.py` | One real Gemini call (opt-in: `RUN_LIVE_GEMINI=1`) |

**Last run (2026-12-05, PostgreSQL 18, Windows):** 58 passed, 2 skipped (the opt-in live Gemini test, and the real-Tesseract test when
`TESSERACT_CMD` is not set). No test calls Gemini or Ollama unless opted in.

## 8. Privacy

| Recipient | Receives | When |
|---|---|---|
| Your PostgreSQL + storage | Everything you ingest, extracted text, knowledge, chats | Always. It is deleted with the source (cascade). |
| Ollama / Whisper (your host) | Passages, questions, audio | Haystack engine. Nothing leaves the host. |
| **Google Gemini API** | Passages, questions, page images, audio | Only when a user selects Gemini. On the **free tier**, Google may use content to improve products. Don't send sensitive data there. |
| Google Gmail API | OAuth tokens (read-only scope) | Only after a user connects Gmail. The refresh token is stored Fernet-encrypted and revoked on disconnect. |

Logs contain route templates, IDs, timings and error types only. They never include document text, queries or
credentials, and a redaction filter masks key, token and password patterns.

## 8b. Security

| Layer | Protection |
|---|---|
| Sign-in | Every page except sign-in needs a password-based session. Passwords are hashed with bcrypt. New passwords need ≥10 characters with letters plus a digit or symbol, must not be a common password, and must not contain the email name. The UI checks this as you type and the server enforces it. |
| Brute force | An account locks for `LOGIN_LOCK_MINUTES` after `LOGIN_MAX_FAILURES` wrong passwords; this is stored in the database. Each client IP is also limited to `LOGIN_MAX_FAILURES_PER_IP` failures per window. Both return the same generic 429 message. Unknown emails take the same time and get the same answer as wrong passwords, so the response doesn't reveal whether an account exists. |
| Sessions | HS256 JWT (`JWT_TTL_MINUTES`) kept in `sessionStorage`, so it is cleared when the tab closes. **Sign out revokes every token on every device**, using a per-user token version. Changing the password does the same. The UI signs out after 30 minutes without activity. Forged, `alg=none` and tampered tokens are rejected (tested). |
| Accounts on public deployments | `ALLOW_REGISTRATION=false`, then `python -m app.manage create-user you@example.com` (the password is typed at a hidden prompt). `reset-password` and `unlock` are also available. |
| HTTP | CSP (scripts, styles and connections only from the same origin; no framing by other sites), `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, a restrictive `Permissions-Policy`, `Cache-Control: no-store` on the API, and HSTS over HTTPS. CORS only allows `CORS_ORIGINS`. |
| Information exposure | The public `/api/health` reports only status, AI mode and OCR availability. Models, URLs and limits are in `/api/system`, which requires sign-in. Logs never contain document text, queries or credentials. |
| Data isolation | Every query filters by owner. The agent's SQL runs as a read-only role over owner-filtered views (§2.4). |
| Gmail OAuth | `gmail.readonly` scope only, with PKCE. The `state` is encrypted, expires and is bound to the browser that started the flow by a one-time HttpOnly nonce cookie, which blocks account-linking (login-CSRF) attacks. The refresh token is Fernet-encrypted at rest and revoked on disconnect. A revoked or expired grant fails with a "reconnect" message. |

## 9. Libraries used (disclosure)

| Library | License | Used for |
|---|---|---|
| FastAPI, Uvicorn, Pydantic, pydantic-settings | MIT / BSD | API server, validation, configuration |
| SQLAlchemy 2, Alembic, psycopg 3 | MIT / LGPL-3.0 | ORM, migrations, PostgreSQL driver |
| PostgreSQL | PostgreSQL License | Database, full-text search, JSONB |
| **Haystack** (`haystack-ai`), `ollama-haystack` | Apache-2.0 | Local LLM pipeline: chat generator, embedders, Agent + Tools |
| **Ollama** + `qwen3.5:2b`, `nomic-embed-text` | MIT / Apache-2.0 | Local model server and models |
| **faster-whisper** (CTranslate2), PyAV | MIT / BSD-3 | Local speech-to-text |
| **google-genai** | Apache-2.0 | Gemini API (generation, embeddings, audio, vision) |
| Tesseract OCR, pytesseract | Apache-2.0 | OCR |
| pypdfium2, Pillow | Apache-2.0 / BSD-3, HPND | PDF text and rendering, images |
| python-pptx, python-docx, openpyxl | MIT | Office files |
| google-api-python-client, google-auth, google-auth-oauthlib | Apache-2.0 | Gmail API and OAuth |
| cryptography | Apache-2.0 / BSD | Fernet encryption of tokens and OAuth state |
| PyJWT, bcrypt | MIT / Apache-2.0 | Authentication |
| APScheduler | MIT | Job queue poller |
| NumPy | BSD-3 | Vector maths |
| google-cloud-storage | Apache-2.0 | Optional GCS storage |
| React, Vite | MIT | Frontend |
| pytest, httpx, fpdf2 | MIT / BSD / LGPL-3.0 | Tests and sample-file generation |

AI assistance: this codebase was written with the help of an AI coding assistant (Claude).

## 10. Repository layout

```
backend/   app/  config · db · models · auth · storage · extraction · ingest · services · jobs
                 ai (Gemini) · haystack_engine · agent (Q&A + SQL sandbox) · gmail · main
           alembic/ (0001-0003) · tests/ · requirements*.txt · entrypoint.sh
frontend/  Vite + React (Ask, Sources, SourceView, Knowledge, Discoveries, Search, Insights, Settings)
sample_data/  make_sample.py · northwind/ · meeting_transcript_ground_truth.txt
eval/      echo_eval.py · echo_questions.json · results/  (+ OCR eval: run_eval.py, dataset/)
streamlit_app/  streamlit_app.py (cloud front end) · requirements.txt · .streamlit/
docs/      ENGINES_AND_DOCKER.md · DEPLOY_STREAMLIT.md · DEPLOY_CLOUD_RUN.md
Dockerfile · docker-compose.yml · .env.example
```

## 11. Known limitations

- **Local models are slow on CPU.** On this laptop, knowledge extraction with `qwen3.5:2b` takes minutes per
  source. A GPU, or the Gemini engine, makes it interactive. A 2B model also extracts less, and less reliably, than Gemini.
- Whisper doesn't identify speakers, and it can misspell names (the sample recording gives "Voltsel" for VoltCell).
  Gemini transcription labels speakers.
- A job that times out leaves its thread running until it finishes. It is marked failed rather than retried, so the
  same work never runs twice at once. You can retry it with **Re-analyse**.
- Gmail is pull-based (Sync button). There is no push notification or watch subscription yet.
- Full-text search uses English stemming.
- JWTs are stored in `sessionStorage`; there is no refresh token. Sign-out and password changes revoke all of a
  user's tokens (per-user token version).
- The current cloud deployment depends on the project PC: the Streamlit app works only while that PC, its
  backend and the tunnel are running, and a quick tunnel gets a new address when restarted (update the
  `ECHO_API_URL` secret). The VM setup in docs/DEPLOY_STREAMLIT.md removes this dependency.
- Answers on the local engine take a few minutes on CPU. While a question is answered, background extraction
  pauses so the answer is not slowed down further.
