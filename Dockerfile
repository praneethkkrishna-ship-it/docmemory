# Echo - organizational memory. One image = API + background worker + React UI, with every
# runtime dependency baked in: Tesseract OCR, Haystack + Ollama client, faster-whisper (with a
# pre-downloaded speech model), and all Python libraries. Ollama itself runs as the `ollama`
# service in docker-compose.yml (official image), so models persist in their own volume.

# ---------- stage 1: build the React app ----------
FROM node:20-alpine AS frontend-build
WORKDIR /fe
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci --no-audit --no-fund || npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- stage 2: API + worker + static UI ----------
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    HF_HOME=/models/hf
# Tesseract OCR engine + English language data (add tesseract-ocr-<lang> packages for more languages)
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt backend/requirements-dev.txt ./
ARG INSTALL_DEV=false
# Python libraries: FastAPI, SQLAlchemy, google-genai, haystack-ai, ollama-haystack, faster-whisper, ...
RUN pip install -r requirements.txt && if [ "$INSTALL_DEV" = "true" ]; then pip install -r requirements-dev.txt; fi
# Pre-download the Whisper model so meeting transcription works offline from the first request
ARG WHISPER_MODEL=base
ENV WHISPER_MODEL=${WHISPER_MODEL}
RUN python -c "from faster_whisper import WhisperModel; WhisperModel('${WHISPER_MODEL}', device='cpu', compute_type='int8')"
COPY backend/ ./
COPY eval/ /eval/
COPY --from=frontend-build /fe/dist /app/static
ENV FRONTEND_DIST=/app/static PORT=8080
RUN useradd --create-home --uid 10001 appuser \
 && mkdir -p /app/data && chown -R appuser /app/data /models
USER appuser
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD curl -fsS "http://localhost:${PORT}/api/health" || exit 1
CMD ["sh", "/app/entrypoint.sh"]
