# Cloud deployment with Streamlit

```
 Browser ──HTTPS──▶ Streamlit Community Cloud           ──HTTPS──▶  Your server (VM, Docker Compose)
                    streamlit_app/streamlit_app.py                  caddy (TLS) → app (FastAPI + worker)
                    (password sign-in, Ask, Sources, …)                           ├─ PostgreSQL
                                                                                  └─ Ollama (Haystack engine)
```

**Why two parts:** Streamlit Community Cloud runs only a Streamlit Python process, with about 1–2.7 GB RAM, no
Docker and no GPU. That can't hold the local language model, Whisper or PostgreSQL. To keep the default engine
local (Haystack + Ollama, **no Gemini credits**), the processing stays in the Echo backend on a server you
control. The Streamlit app is the cloud front end that people use.

Gemini is used only when a user switches to it in Settings, or picks it for a single question. The defaults below
keep everyone on Haystack + Tesseract.

## 0. Quick option: backend on your own PC + Cloudflare tunnel (how it is deployed now)

No server needed: the backend keeps running on the PC where it already works, and a Cloudflare quick tunnel
gives it a public HTTPS address. Good for a demo; it only works while the PC is on and the tunnel runs.

1. In `.env`, turn off self-registration and allow many sign-ins from one address (every visitor reaches the
   backend through the tunnel, so they share one IP; the per-account lockout still applies):
   ```ini
   ALLOW_REGISTRATION=false
   LOGIN_MAX_FAILURES_PER_IP=200
   ```
   Restart the backend.
2. Install and start the tunnel (no Cloudflare account needed):
   ```powershell
   winget install --id Cloudflare.cloudflared -e
   & "C:\Program Files (x86)\cloudflared\cloudflared.exe" tunnel --no-autoupdate --url http://localhost:8000
   ```
   It prints an address like `https://<random-words>.trycloudflare.com`. Check `<address>/api/health`.
3. Deploy the Streamlit app as in §2 below, with the secret `ECHO_API_URL = "https://<random-words>.trycloudflare.com"`.
4. Keep the PC awake (Settings → Power → Sleep: Never while plugged in). If the tunnel restarts, it gets a new
   address: update the secret in Streamlit (⋮ → Settings → Secrets) and reboot the app.

Connect Gmail on `http://localhost:8000` on that PC (the OAuth redirect URI stays the localhost one).

## 1. Backend on a server

You need a Linux VM with Docker, at least 4 vCPU and 16 GB RAM (more vCPU, or a GPU, makes local answers faster),
and a DNS name pointing at it, e.g. `echo.example.com`. Ports 80 and 443 must be open.

```bash
git clone <your repo> echo && cd echo
cp .env.example .env
```

Edit `.env`:

```ini
JWT_SECRET=<python -c "import secrets; print(secrets.token_urlsafe(48))">
TOKEN_ENCRYPTION_KEY=<python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())">
POSTGRES_PASSWORD=<a long random password>
DEFAULT_AI_ENGINE=haystack        # nobody uses Gemini unless they switch it on themselves
DEFAULT_OCR_ENGINE=tesseract
ALLOW_REGISTRATION=false          # accounts are created by you (below)
ECHO_DOMAIN=echo.example.com
FRONTEND_URL=https://echo.example.com
# All Streamlit users reach the backend from Streamlit's servers, so the per-IP limit must be
# higher; the per-account lockout (LOGIN_MAX_FAILURES) still protects each account.
LOGIN_MAX_FAILURES_PER_IP=200
# GEMINI_API_KEY / GEMINI_MODEL: optional. Leave empty to make Gemini impossible to use.
```

Start the stack with the HTTPS proxy, then create your account. The password is typed at a hidden prompt:

```bash
docker compose --profile public up -d --build
docker compose logs -f ollama-pull          # first start downloads ~3 GB of models
docker compose exec app python -m app.manage create-user you@example.com
```

Check: `https://echo.example.com/api/health` returns `{"status":"ok",…}`. The full Echo web UI is also served at
that address, and Gmail is connected there (see below).

## 2. Streamlit front end

1. Push this repository to GitHub. A private repository is fine. Never commit `.env` or `.streamlit/secrets.toml`.
2. At <https://share.streamlit.io>, choose **Create app → Deploy a public app from GitHub**.
   - Repository and branch: yours
   - Main file path: `streamlit_app/streamlit_app.py`
   - **Advanced settings:** Python 3.12. Under Secrets, add:
     ```toml
     ECHO_API_URL = "https://echo.example.com"
     ```
3. Deploy. Streamlit installs `streamlit_app/requirements.txt` (only `streamlit` and `requests`).
4. Optional extra layer: in the app's **Settings → Sharing**, make it private and invite only your viewers. They then
   need a Streamlit/Google sign-in *and* their Echo password.

To try it locally first:

```powershell
cd streamlit_app; $env:ECHO_API_URL="http://localhost:8000"; & "$HOME\docmemory-dev\venv\Scripts\python.exe" -m streamlit run streamlit_app.py
```

## 3. "Continue with Google" sign-in (optional)

People can sign in with Google instead of a password, **only** if an Echo account with the same verified e-mail
already exists. Streamlit signs them in with Google, then the backend checks Google's signed ID token and issues a
normal Echo session.

1. Google Cloud Console → APIs & Services → Credentials → your OAuth client (type *Web application*). Add the
   authorised redirect URI `https://<your-app>.streamlit.app/oauth2callback`.
2. Streamlit app → ⋮ → Settings → Secrets, add:
   ```toml
   [auth]
   redirect_uri = "https://<your-app>.streamlit.app/oauth2callback"
   cookie_secret = "<a long random string>"
   client_id = "<OAuth client ID>"
   client_secret = "<OAuth client secret>"
   server_metadata_url = "https://accounts.google.com/.well-known/openid-configuration"
   expose_tokens = "id"
   ```
3. Backend `.env`: if this OAuth client is not the Gmail one, set `GOOGLE_SIGNIN_CLIENT_IDS=<OAuth client ID>`.
   Restart the backend. The button appears on the sign-in page once both sides are configured.

Gmail: once connected, the backend checks for new mail every 5 minutes (`GMAIL_AUTO_SYNC_MINUTES`, 0 = off).

## Security of this setup

- **Password on every visit.** The Streamlit app shows only the sign-in form until the backend accepts the email and
  password. The session token lives in the Streamlit server session, not in the browser. "Sign out" revokes it
  on the backend, on all devices. Sessions end automatically after 30 minutes without activity.
- **HTTPS only.** The Streamlit app refuses to send passwords to a non-HTTPS backend (except localhost). Caddy
  obtains and renews the TLS certificate automatically, and the backend sends HSTS.
- **Private services stay private.** PostgreSQL and Ollama aren't published at all. The app's own port is bound
  to `127.0.0.1`, so the only way in is through Caddy on 443. Keep `APP_BIND` at its default; uvicorn trusts
  `X-Forwarded-For` because only Caddy can reach the app.
- **No self-registration.** `ALLOW_REGISTRATION=false`. Accounts come from `python -m app.manage create-user`;
  `reset-password` and `unlock` are also available.
- **Brute-force protection.** An account locks after 5 wrong passwords for 15 minutes, with a per-IP limit on top.
- **Gmail OAuth must run in the user's own browser**, because the callback is bound to that browser by a one-time
  cookie. Connect Gmail once on `https://echo.example.com` (Sources → Gmail). Synced e-mails then appear in
  Streamlit too. In Google Cloud Console, the OAuth client's redirect URI must be
  `https://echo.example.com/api/gmail/callback`.

## What runs where

| Component | Streamlit Cloud | Your server |
|---|---|---|
| Sign-in form, pages, uploads, chat UI | ✅ | (the backend also serves its own React UI) |
| Password check, sessions, lockout | | ✅ |
| Extraction, OCR (Tesseract), Whisper, Haystack + Ollama | | ✅ |
| Database and stored files | | ✅ |
| Gemini (only if a user chooses it) | | ✅ calls Google from the server; the key never reaches Streamlit |
