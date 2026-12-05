# Engines (Haystack / Gemini, Tesseract / Gemini) and Docker deployment

## 1. Choosing engines in the UI

**Settings** (top navigation) has two controls per user. They are stored in `user_settings` and applied by the
background jobs:

| Control | Option | What runs |
|---|---|---|
| **Answers, knowledge, embeddings, transcription** | **Haystack (local)** | Haystack `OllamaChatGenerator` (default `qwen3.5:2b`) for knowledge extraction, link judging and the chat agent; Haystack `OllamaDocumentEmbedder` (`nomic-embed-text`) for semantic search and discovery; `faster-whisper` (`base`) for meeting recordings. Nothing leaves your server. |
| | **Gemini** | Google Gemini (`GEMINI_MODEL`) for the same steps, `gemini-embedding-001` embeddings and speaker-labelled transcription. Counts against your Gemini quota. |
| **Images and scanned pages** | **Tesseract only** | Tesseract text is final (a person can still edit and approve it). No AI call. |
| | **Tesseract + Gemini vision** | Tesseract first, then Gemini reads the page image and proposes a corrected text, shown separately for review. One Gemini request per page. |

- The **Ask** page also has a per-question engine selector (defaults to the Settings value).
- Changing an engine affects new uploads and new questions. Use **Re-analyse** on a source to reprocess it with the
  current engine. Embeddings are stored with their model name, and vectors from different models are never compared.
- Defaults for new users come from `DEFAULT_AI_ENGINE` / `DEFAULT_OCR_ENGINE`.
- Token budgets (`MAX_TOKENS_PER_*`) count paid Gemini usage only. Local Ollama/Whisper calls are recorded on the
  Insights page but don't count towards the budget.
- No silent fallback: if the chosen engine is unavailable (Ollama not running, model not pulled, Gemini quota
  exhausted), the job fails with a message that says what to fix. It never switches engine or invents output.

## 2. Chat sessions run in the backend

`POST /api/ask` saves the question, creates the assistant message with `status = "processing"`, and enqueues a
durable `answer` job (same queue as ingestion: retries, timeouts, survives restarts). It returns `202` immediately.
The UI polls `GET /api/conversations/{id}` until the message is `done` or `failed`. The user can leave the page and
come back.

| Engine | How an answer is produced |
|---|---|
| Gemini | Gemini function calling with three tools: `run_sql` (read-only SQL over the `echo.*` views; the schema is in the system prompt), `search_memory` (keyword + semantic) and `read_passage`. |
| Haystack | **Haystack `Agent`** with `OllamaChatGenerator` and the same three tools as Haystack `Tool`s. Because small local models plan less reliably, the best passages are retrieved first (RAG) and given to the agent as untrusted context. The agent can still call the tools. |

Both engines must cite passages as `[P1]`. Citations that don't match a passage the tools actually returned are
removed and reported under "Show how this was found".

## 3. Docker: one command for the whole stack

`docker-compose.yml` + `Dockerfile` install and start everything:

| Service | Image | Purpose |
|---|---|---|
| `db` | `postgres:16-alpine` | memory database, full-text search, sandboxed SQL views |
| `ollama` | `ollama/ollama` | local LLM + embedding server for the Haystack engine |
| `ollama-pull` | `ollama/ollama` | one-shot: pulls `OLLAMA_CHAT_MODEL` and `OLLAMA_EMBED_MODEL`, then exits |
| `app` | built from `Dockerfile` | API + background worker + React UI. The image contains Tesseract OCR, Haystack (`haystack-ai`, `ollama-haystack`), `faster-whisper` with the Whisper model pre-downloaded, and all Python libraries. Runs `alembic upgrade head` on start. |

```bash
cp .env.example .env
# set JWT_SECRET and TOKEN_ENCRYPTION_KEY (commands are in .env.example);
# GEMINI_API_KEY is optional - without it, choose Haystack + Tesseract in Settings
docker compose up -d --build
# first start downloads the Ollama models (~3 GB for qwen3.5:2b + nomic-embed-text)
docker compose logs -f ollama-pull app
# open http://localhost:8080
```

Useful variables (in `.env` or the shell): `POSTGRES_PASSWORD`, `APP_PORT` (default 8080), `FRONTEND_URL`
(public URL, used for the Gmail OAuth redirect), `OLLAMA_CHAT_MODEL` (e.g. `qwen2.5:7b` for better answers if the
host has ~8 GB RAM free), `WHISPER_MODEL` (`tiny` … `large-v3`, baked into the image at build time).

Tests inside Docker: `docker compose --profile test run --rm tests`.

### GPU

Uncomment the `deploy:` block under `ollama` (needs the NVIDIA Container Toolkit). For Whisper on GPU, set
`WHISPER_DEVICE=cuda` and `WHISPER_COMPUTE_TYPE=float16` (needs a CUDA-enabled base image).

## 4. Deploying the compose stack to the cloud (Google Compute Engine example)

Cloud Run runs one container and can't host Ollama efficiently, so the full stack (with the local engine) goes on
a VM. Cloud Run (see `DEPLOY_CLOUD_RUN.md`) remains an option for a Gemini-only deployment.

```bash
gcloud compute instances create echo-vm --zone=europe-west1-b --machine-type=e2-standard-4 \
  --boot-disk-size=60GB --image-family=debian-12 --image-project=debian-cloud --tags=http-server
gcloud compute firewall-rules create echo-http --allow=tcp:8080 --target-tags=http-server
gcloud compute ssh echo-vm --zone=europe-west1-b
# on the VM:
curl -fsSL https://get.docker.com | sh && sudo usermod -aG docker $USER && newgrp docker
git clone <your repo> echo && cd echo && cp .env.example .env && nano .env   # secrets, FRONTEND_URL=http://<VM-IP>:8080
docker compose up -d --build
```

Sizing and cost:
- `e2-standard-4` (4 vCPU, 16 GB) runs `qwen3.5:2b` on CPU. Expect roughly 10–60 s per answer and about
  1–3 minutes of knowledge extraction per document.
- A GPU VM (e.g. `g2-standard-4` with an L4) makes local answers about 10× faster at a higher hourly price.
- Put HTTPS in front (Caddy, nginx or a Google load balancer) before real use.
- Back up the `pgdata` and `storage` volumes.

## 5. Status in this repository

| Item | Status |
|---|---|
| Haystack engine (Ollama chat + embeddings, Haystack Agent with tools) | Implemented; tested with a scripted generator inside the real Haystack `Agent`; run locally against Ollama `qwen3.5:2b` + `nomic-embed-text` (see README) |
| faster-whisper local transcription | Implemented; installed locally |
| Settings controls, per-question engine, background chat jobs | Implemented, tested |
| `Dockerfile` / `docker-compose.yml` | Written and YAML-validated. **Not built or run here**, because Docker can't run on the dev PC (CPU virtualization is off in the firmware). |
