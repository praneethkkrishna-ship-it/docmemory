"""Echo - Streamlit front end (for Streamlit Community Cloud or any Streamlit host).

This app is a thin, password-protected client of the Echo API. All processing happens in the Echo
backend (FastAPI + PostgreSQL + Haystack/Ollama, deployed with docker-compose), so the local
models keep working and nothing is sent to Gemini unless a user explicitly chooses Gemini.

Configuration (Streamlit secrets or environment variables):
    ECHO_API_URL   base URL of the Echo backend, e.g. https://echo.example.com  (HTTPS required
                   unless it is localhost)

Security:
  * every page except sign-in requires a password session; the token lives only in this Streamlit
    session (server side), never in the browser, and is revoked on the backend at sign-out
  * automatic sign-out after IDLE_MINUTES without interaction
  * passwords are only ever sent to an HTTPS backend (or localhost during development)
  * the engine defaults to the user's Settings (Haystack); Gemini is used only when chosen
"""
from __future__ import annotations

import os
import re
import time
from typing import Optional
from urllib.parse import urlparse

import requests
import streamlit as st

IDLE_MINUTES = 30
ENGINES = {"": "Engine from Settings", "haystack": "Haystack (local)", "gemini": "Gemini (uses API credits)"}
SWITCH = {"": "Default", "haystack": "Local", "gemini": "Gemini"}
KIND_ICON = {"pdf": "📄", "image": "🖼️", "pptx": "📊", "docx": "📝", "spreadsheet": "📈", "csv": "📈",
             "email": "✉️", "mailbox": "📬", "audio": "🎙️", "video": "🎬", "text": "🗒️"}
ITEM_LABEL = {"decision": "Decision", "action_item": "Action item", "issue": "Issue", "solution": "Solution",
              "risk": "Risk", "lesson": "Lesson", "event": "Event", "fact": "Fact"}

st.set_page_config(page_title="Echo - organizational memory", page_icon="◎", layout="wide")


# ------------------------------------------------------------------ configuration
def api_base() -> str:
    url = ""
    try:
        sec = st.secrets.to_dict()
        for k, v in sec.items():  # top-level key, any case
            if k.lower() == "echo_api_url" and isinstance(v, str):
                url = v
        if not url:  # also accept it inside a [section]
            for v in sec.values():
                if isinstance(v, dict):
                    for k2, v2 in v.items():
                        if k2.lower() == "echo_api_url" and isinstance(v2, str):
                            url = v2
    except Exception:  # no secrets file
        pass
    url = (url or os.environ.get("ECHO_API_URL") or "").strip().strip('"').rstrip("/")
    if not url:
        if os.environ.get("HOSTNAME", "").startswith("streamlit") or os.path.isdir("/mount/src"):
            st.error('The ECHO_API_URL secret is not set. In Streamlit Cloud open the app\'s ⋮ → Settings → '
                     'Secrets, add the line  ECHO_API_URL = "https://your-backend-address"  and save.')
            st.stop()
        url = "http://localhost:8000"  # local development
    host = urlparse(url).hostname or ""
    if urlparse(url).scheme != "https" and host not in ("localhost", "127.0.0.1", "::1"):
        st.error("ECHO_API_URL must use HTTPS (passwords would otherwise travel unencrypted).")
        st.stop()
    return url


BASE = api_base()

# Official multicolour Google "G" mark (Google sign-in branding guidelines), used on the Google buttons.
GOOGLE_G = ("data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA0OCA0OCI+"
            "PHBhdGggZmlsbD0iI0VBNDMzNSIgZD0iTTI0IDkuNWMzLjU0IDAgNi43MSAxLjIyIDkuMjEgMy42bDYuODUtNi44NUMzNS45IDIuMzggMzAu"
            "NDcgMCAyNCAwIDE0LjYyIDAgNi41MSA1LjM4IDIuNTYgMTMuMjJsNy45OCA2LjE5QzEyLjQzIDEzLjcyIDE3Ljc0IDkuNSAyNCA5LjV6Ii8+"
            "PHBhdGggZmlsbD0iIzQyODVGNCIgZD0iTTQ2Ljk4IDI0LjU1YzAtMS41Ny0uMTUtMy4wOS0uMzgtNC41NUgyNHY5LjAyaDEyLjk0Yy0uNTgg"
            "Mi45Ni0yLjI2IDUuNDgtNC43OCA3LjE4bDcuNzMgNmM0LjUxLTQuMTggNy4wOS0xMC4zNiA3LjA5LTE3LjY1eiIvPjxwYXRoIGZpbGw9IiNG"
            "QkJDMDUiIGQ9Ik0xMC41MyAyOC41OWMtLjQ4LTEuNDUtLjc2LTIuOTktLjc2LTQuNTlzLjI3LTMuMTQuNzYtNC41OWwtNy45OC02LjE5Qy45"
            "MiAxNi40NiAwIDIwLjEyIDAgMjRjMCAzLjg4LjkyIDcuNTQgMi41NiAxMC43OGw3Ljk3LTYuMTl6Ii8+PHBhdGggZmlsbD0iIzM0QTg1MyIg"
            "ZD0iTTI0IDQ4YzYuNDggMCAxMS45My0yLjEzIDE1Ljg5LTUuODFsLTcuNzMtNmMtMi4xNSAxLjQ1LTQuOTIgMi4zLTguMTYgMi4zLTYuMjYg"
            "MC0xMS41Ny00LjIyLTEzLjQ3LTkuOTFsLTcuOTggNi4xOUM2LjUxIDQyLjYyIDE0LjYyIDQ4IDI0IDQ4eiIvPjwvc3ZnPg==")
GOOGLE_BTN_CSS = f"""<style>
.st-key-google_signin button, .st-key-gmail_sync button, a.google-btn {{
  background: #FFFFFF url("{GOOGLE_G}") no-repeat 14px center / 18px 18px !important;
  color: #1F1F1F !important; border: 1px solid #747775 !important; border-radius: 20px !important;
  padding: 0.5rem 1.2rem 0.5rem 44px !important; font-weight: 500; text-decoration: none !important;
  display: inline-block; font-family: Roboto, Arial, sans-serif; font-size: 0.95rem;
}}
.st-key-google_signin button:hover, .st-key-gmail_sync button:hover, a.google-btn:hover {{ background-color: #F2F2F2 !important; }}
.st-key-google_signin button p, .st-key-gmail_sync button p {{ color: #1F1F1F !important; }}
</style>"""


def google_signin_available(health: dict) -> bool:
    """The backend accepts Google ID tokens and this Streamlit app has [auth] configured in its secrets."""
    try:
        return bool(health.get("google_signin")) and "auth" in st.secrets
    except Exception:
        return False


def google_logged_in() -> bool:
    try:
        return bool(st.user.get("is_logged_in"))
    except Exception:
        return False


def finish_google_signin() -> None:
    """After Google redirects back: exchange Google's signed ID token for an Echo session."""
    try:
        id_token = st.user.tokens["id"]
        tok = call("POST", "/auth/google", json={"id_token": id_token}, auth=False)["access_token"]
    except (ApiError, KeyError, AttributeError) as e:
        st.session_state.signout_reason = (str(e) if isinstance(e, ApiError)
                                           else "Google sign-in is not set up correctly (expose_tokens = \"id\").")
        st.logout()
        return
    st.session_state.token = tok
    st.session_state.email = (st.user.get("email") or "").lower()
    st.session_state.last_active = time.time()


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def call(method: str, path: str, *, json=None, files=None, params=None, auth=True, timeout=60):
    headers = {}
    if auth and st.session_state.get("token"):
        headers["Authorization"] = "Bearer " + st.session_state.token
    try:
        r = requests.request(method, f"{BASE}/api{path}", json=json, files=files, params=params, headers=headers,
                             timeout=timeout)
    except requests.RequestException:
        raise ApiError(0, f"The Echo backend at {BASE} is unreachable. Check the ECHO_API_URL secret "
                          "and that the backend (and its tunnel) is running.") from None
    if r.status_code == 401 and auth:
        sign_out(server=False, reason="Your session ended. Please sign in again.")
        st.rerun()
    if not r.ok:
        try:
            detail = r.json().get("detail")
            msg = detail if isinstance(detail, str) else "; ".join(d.get("msg", "") for d in detail or [])
        except Exception:
            msg = f"HTTP {r.status_code}"
        raise ApiError(r.status_code, msg or f"HTTP {r.status_code}")
    return r.json() if r.content and r.headers.get("content-type", "").startswith("application/json") else None


def password_problem(pw: str, email: str = "") -> str | None:
    """Same rules as the server (app/security.py); the server enforces them."""
    if len(pw) < 10:
        return "At least 10 characters."
    if not re.search(r"[A-Za-z]", pw) or not re.search(r"[^A-Za-z]", pw):
        return "Use letters and at least one digit or symbol."
    if len(set(pw)) < 4:
        return "Too simple."
    name = email.split("@")[0].lower()
    if len(name) >= 4 and name in pw.lower():
        return "Must not contain your email name."
    return None


# ------------------------------------------------------------------ session
def sign_out(server: bool = True, reason: str | None = None) -> None:
    if server and st.session_state.get("token"):
        try:
            call("POST", "/auth/logout")  # revokes every token of this user on the backend
        except ApiError:
            pass
    for k in list(st.session_state.keys()):
        del st.session_state[k]
    if reason:
        st.session_state.signout_reason = reason
    if google_logged_in():
        st.logout()


def check_idle() -> None:
    now = time.time()
    last = st.session_state.get("last_active", now)
    if st.session_state.get("token") and now - last > IDLE_MINUTES * 60:
        sign_out(reason=f"Signed out after {IDLE_MINUTES} minutes of inactivity.")
    st.session_state.last_active = now


def login_page() -> None:
    health = {}
    try:
        health = call("GET", "/health", auth=False)
    except ApiError as e:
        st.error(str(e))
    st.title("◎ Echo")
    st.caption("Organizational memory: documents, e-mail, meetings and spreadsheets you can question.")
    if st.session_state.get("signout_reason"):
        st.info(st.session_state.pop("signout_reason"))
    tabs = ["Sign in"] + (["Create account"] if health.get("registration", True) else [])
    for tab, name in zip(st.tabs(tabs), tabs):
        with tab:
            with st.form(f"auth-{name}", clear_on_submit=False):
                email = st.text_input("Email", key=f"email-{name}", autocomplete="username")
                pw = st.text_input("Password", type="password", key=f"pw-{name}",
                                   autocomplete="current-password" if name == "Sign in" else "new-password")
                pw2 = st.text_input("Repeat password", type="password", key="pw2") if name != "Sign in" else None
                if name != "Sign in":
                    st.caption("At least 10 characters, with letters and a digit or symbol.")
                if st.form_submit_button(name, type="primary"):
                    if name != "Sign in":
                        problem = password_problem(pw, email)
                        if problem or pw != pw2:
                            st.error(problem or "Passwords do not match.")
                            return
                    try:
                        path = "/auth/login" if name == "Sign in" else "/auth/register"
                        tok = call("POST", path, json={"email": email, "password": pw}, auth=False)["access_token"]
                    except ApiError as e:
                        st.error(str(e))
                        return
                    st.session_state.token = tok
                    st.session_state.email = email.lower()
                    st.session_state.last_active = time.time()
                    st.rerun()
    if google_signin_available(health):
        st.markdown(GOOGLE_BTN_CSS, unsafe_allow_html=True)
        st.markdown('<div class="echo-section" style="margin-left:0">or</div>', unsafe_allow_html=True)
        if st.button("Continue with Google", key="google_signin"):
            st.login()
        st.caption("Signs you in with your Google e-mail, and creates your Echo account the first time."
                   if health.get("registration", True) else
                   "Works for existing Echo accounts with the same Google e-mail.")
    if not health.get("registration", True):
        st.caption("New accounts are created by an administrator.")


# ------------------------------------------------------------------ pages
def page_ask() -> None:
    st.header("Ask your organisation's memory")
    convs = call("GET", "/conversations") or []
    with st.sidebar:
        st.markdown('<div class="echo-section">Recents</div>', unsafe_allow_html=True)
        for c in convs[:30]:
            title = c.get("title") or "Conversation"
            if st.button(title if len(title) <= 34 else title[:33] + "…", key="c" + c["id"], width="stretch",
                         type="secondary" if c["id"] == st.session_state.get("conv") else "tertiary", help=title):
                st.session_state.conv = c["id"]
                st.rerun()
    conv_id = st.session_state.get("conv")

    messages = call("GET", f"/conversations/{conv_id}")["messages"] if conv_id else []
    for m in messages:
        with st.chat_message("user" if m["role"] == "user" else "assistant"):
            render_message(m)
    pending = next((m for m in messages if m["role"] == "assistant" and m["status"] == "processing"), None)
    processing = pending is not None

    # Engine switch | question box | Stop. "" = the engine from Settings (Haystack by default);
    # Gemini is used only when the user picks it here.
    c_engine, c_input, c_stop = st.columns([1.2, 5, 1], vertical_alignment="bottom")
    with c_engine:
        engine = st.selectbox("Engine", list(SWITCH), format_func=SWITCH.get, key="engine",
                              label_visibility="collapsed",
                              help="Defaults to your Settings. Gemini is used only if you pick it.")
    with c_input:
        q = st.chat_input("Echo is answering… press Stop to cancel" if processing
                          else ("Ask a follow-up…" if conv_id else "Ask a question…"), disabled=processing)
    with c_stop:
        stop = st.button("Stop", key="stop_answer", icon=":material/stop_circle:", disabled=not processing,
                         width="stretch", help="Stop the answer that is being written")
    if engine == "gemini":
        st.caption("⚠️ This question goes to Google Gemini and uses your API quota/credits.")
    if stop and pending:
        try:
            call("POST", f"/conversations/{conv_id}/messages/{pending['id']}/stop")
        except ApiError as e:
            st.error(str(e))
        st.rerun()
    if q:
        try:
            r = call("POST", "/ask", json={"question": q, "conversation_id": conv_id, "engine": engine or None})
        except ApiError as e:
            st.error(str(e))
            return
        st.session_state.conv = r["conversation_id"]
        st.rerun()  # the next run shows the question, an active Stop button, and waits for the answer
    if pending:
        if wait_for_answer(conv_id, pending["id"]):
            st.rerun()


def wait_for_answer(conv_id: str, msg_id: str, limit_s: int = 600) -> bool:
    """Polls until the answer is finished; True when it is. Clicking Stop interrupts this and reruns the page."""
    with st.status("Echo is searching your memory… (Stop cancels it)", expanded=False) as s:
        t0 = time.time()
        while time.time() - t0 < limit_s:
            msgs = call("GET", f"/conversations/{conv_id}")["messages"]
            m = next((x for x in msgs if x["id"] == msg_id), None)
            if m is None or m["status"] != "processing":
                return True
            s.update(label=f"Echo is searching your memory… {int(time.time() - t0)}s (Stop cancels it)")
            time.sleep(3)
        s.update(label="Still working in the background. Reopen this conversation later.", state="running")
    return False


def documents_by_id() -> dict:
    """id -> document (filename, mime type), refreshed at most once a minute."""
    cached = st.session_state.get("_docs_cache")
    if not cached or time.time() - cached[0] > 60:
        try:
            cached = (time.time(), {d["id"]: d for d in call("GET", "/documents") or []})
        except ApiError:
            cached = (time.time(), {})
        st.session_state._docs_cache = cached
    return cached[1]


def file_fetcher(doc_id: str):
    """Fetches the original file only when 'Open file' is clicked (runs on another thread, so the token is
    captured here instead of being read from session state)."""
    token, url = st.session_state.get("token"), f"{BASE}/api/documents/{doc_id}/source"

    def fetch() -> bytes:
        r = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=120)
        r.raise_for_status()
        return r.content
    return fetch


def render_message(m: dict) -> None:
    if m["role"] == "user":
        st.markdown(m["content"])
        return
    if m["status"] == "processing":
        st.markdown("_Processing…_")
        return
    if m["status"] == "failed":
        st.error(m.get("error") or "The answer failed.")
        return
    st.markdown(m["content"])
    if m.get("engine"):
        st.caption(f"{ENGINES.get(m['engine'], m['engine']).split(' (uses')[0]}"
                   f"{' · ' + m['model'] if m.get('model') else ''}")
    cites = m.get("citations") or []
    if cites:
        docs = documents_by_id()
        with st.expander(f"Sources ({len(cites)})", expanded=True):
            for c in cites:
                when = f" · {c['date']}" if c.get("date") else ""
                left, right = st.columns([5, 1], vertical_alignment="center")
                with left:
                    st.markdown(f"**[{c['ref']}] {KIND_ICON.get(c.get('kind'), '📄')} {c['title']}** - "
                                f"{c.get('label') or ''}{when}")
                    if c.get("quote"):
                        st.caption(c["quote"][:280])
                d = docs.get(c.get("document_id"))
                if d:
                    with right:
                        st.download_button("Open file", data=file_fetcher(d["id"]), file_name=d["filename"],
                                           mime=d.get("mime_type") or "application/octet-stream",
                                           key=f"open-{m['id']}-{c['ref']}", icon=":material/open_in_new:",
                                           on_click="ignore", width="stretch")


def gmail_card() -> None:
    """Gmail under the upload box: status, 'Sync now', or how to connect."""
    st.markdown(GOOGLE_BTN_CSS, unsafe_allow_html=True)
    try:
        gm = call("GET", "/gmail")
    except ApiError:
        return
    st.markdown(f'<div style="display:flex;align-items:center;gap:8px;margin-top:0.6rem">'
                f'<img src="{GOOGLE_G}" width="18" height="18" alt="Google"/><b>Gmail</b></div>',
                unsafe_allow_html=True)
    mins = gm.get("auto_sync_minutes") or 0
    if gm.get("connected"):
        last = (gm.get("last_sync_at") or "")[:16].replace("T", " ")
        st.caption(f"Connected as {gm.get('email')} (read-only). "
                   + (f"Checks for new mail every {mins} minutes. " if mins else "")
                   + (f"Last sync: {last} UTC." if last else ""))
        job = gm.get("last_job") or {}
        if job.get("status") in ("pending", "running"):
            st.caption("A sync is in progress…")
        if st.button("Sync Gmail now", key="gmail_sync"):
            try:
                call("POST", "/gmail/sync", json={})
                st.success("Sync started. New e-mails appear in the list below in a minute or two.")
            except ApiError as e:
                st.error(str(e))
    elif gm.get("configured"):
        st.markdown('<a class="google-btn" href="http://localhost:8000/#/sources" target="_blank" '
                    'rel="noopener">Continue with Google</a>', unsafe_allow_html=True)
        st.caption("Connect Gmail once on the computer that runs Echo (Google sends you back to that machine). "
                   + (f"After that, new mail is imported automatically every {mins} minutes." if mins else ""))
    else:
        st.caption("Gmail is not set up on this server.")


def page_sources() -> None:
    st.header("Sources")
    files = st.file_uploader("Add documents, e-mails, spreadsheets, images or meeting recordings",
                             accept_multiple_files=True,
                             type=["pdf", "pptx", "docx", "xlsx", "csv", "png", "jpg", "jpeg", "eml", "mbox",
                                   "mp3", "wav", "m4a", "flac", "mp4", "webm", "ogg", "txt", "md"])
    if files and st.button(f"Upload {len(files)} file(s)", type="primary"):
        for f in files:
            try:
                call("POST", "/documents", files={"file": (f.name, f.getvalue(), f.type or "application/octet-stream")},
                     timeout=300)
                st.success(f"{f.name}: queued")
            except ApiError as e:
                st.error(f"{f.name}: {e}")
    gmail_card()
    docs = call("GET", "/documents") or []
    if not docs:
        st.info("No sources yet.")
        return
    rows = [{"": KIND_ICON.get(d["kind"], ""), "Source": d["title"], "Kind": d["kind"], "Text": d["status"],
             "Knowledge": d["knowledge_status"], "Date": (d.get("occurred_at") or "")[:10],
             "Note": d.get("knowledge_error") or d.get("error") or ""} for d in docs]
    st.dataframe(rows, width="stretch", hide_index=True)
    with st.expander("Manage a source"):
        pick = st.selectbox("Source", docs, format_func=lambda d: d["title"])
        c1, c2 = st.columns(2)
        if c1.button("Re-analyse with my current engine"):
            try:
                call("POST", f"/documents/{pick['id']}/reanalyse")
                st.success("Queued.")
            except ApiError as e:
                st.error(str(e))
        confirm = c2.checkbox("I understand this permanently deletes the source and its knowledge")
        if c2.button("Delete", disabled=not confirm):
            call("DELETE", f"/documents/{pick['id']}")
            st.rerun()


def page_knowledge() -> None:
    st.header("Knowledge")
    kind = st.selectbox("Kind", [""] + list(ITEM_LABEL), format_func=lambda k: ITEM_LABEL.get(k, "All kinds"))
    q = st.text_input("Filter")
    items = call("GET", "/knowledge", params={k: v for k, v in {"kind": kind, "q": q}.items() if v}) or []
    if not items:
        st.info("Nothing yet. Knowledge is extracted automatically after a source is processed.")
    for i in items[:200]:
        superseded = (i.get("status") or "") == "superseded"
        title = f"~~{i['title']}~~ (superseded)" if superseded else i["title"]
        with st.container(border=True):
            st.markdown(f"**{ITEM_LABEL.get(i['kind'], i['kind'])}** · {title}")
            meta = " · ".join(x for x in [i.get("source_title"), i.get("page_label"), i.get("occurred_on"),
                                          i.get("owner_name") and f"owner {i['owner_name']}",
                                          i.get("due_on") and f"due {i['due_on']}"] if x)
            st.caption(meta)
            if i.get("detail"):
                st.write(i["detail"])
            for link in i.get("links", []):
                st.caption(f"↔ {link['relation']} ({link['direction']}): {link['item']['title']}")


def page_discoveries() -> None:
    st.header("Forgotten knowledge")
    st.caption("When a new source arrives, Echo compares its issues, decisions and solutions with everything already "
               "in memory, including other projects, and surfaces older items that help.")
    disc = call("GET", "/discoveries") or []
    if not disc:
        st.info("No discoveries yet.")
    for d in disc:
        with st.container(border=True):
            st.markdown(f"**{d['headline']}**  \n`{d['relation']}`")
            st.write(d["explanation"])
            n, p = d.get("new_item") or {}, d.get("past_item") or {}
            st.caption(f"New: {n.get('title', '')} ({n.get('source_title', '')}) → "
                       f"Earlier: {p.get('title', '')} ({p.get('source_title', '')})")
            if st.button("Dismiss", key="d" + d["id"]):
                call("POST", f"/discoveries/{d['id']}/dismiss")
                st.rerun()


def page_search() -> None:
    st.header("Search")
    with st.form("search"):
        q = st.text_input("Search all sources")
        mode = st.radio("Mode", ["keyword", "hybrid"], horizontal=True,
                        format_func=lambda m: {"keyword": "Keyword", "hybrid": "Keyword + meaning"}[m])
        go = st.form_submit_button("Search")
    if go and q.strip():
        try:
            r = call("POST", "/search", json={"q": q, "mode": mode, "limit": 20})
        except ApiError as e:
            st.error(str(e))
            return
        if r.get("note"):
            st.caption(r["note"])
        for x in r["results"]:
            with st.container(border=True):
                st.markdown(f"**{x['title']}** · {x.get('label') or 'page ' + str(x['page_number'])}")
                st.write(x["snippet"].replace("⟪", "**").replace("⟫", "**"))
        if not r["results"]:
            st.info("No matches.")


def page_insights() -> None:
    st.header("Insights")
    a, u = call("GET", "/analytics"), call("GET", "/usage")
    c = st.columns(5)
    c[0].metric("Sources", sum(a["sources_by_kind"].values()))
    c[1].metric("Knowledge items", sum(a["items_by_kind"].values()))
    c[2].metric("Open action items", a["open_action_items"])
    c[3].metric("Discoveries", a["discoveries"])
    c[4].metric("Changed / conflicting", a["conflicts"])
    if a.get("processing"):
        st.info(f"{a['processing']} source(s) still processing.")
    st.subheader("AI usage")
    st.dataframe([{"Purpose": r["purpose"], "Calls": r["calls"], "Tokens": r["tokens"],
                   "Avg latency (s)": round(r["avg_latency_ms"] / 1000, 1)} for r in a["ai_usage"]],
                 hide_index=True, width="stretch")
    st.caption(f"Paid (Gemini) budget, last 24 h: {u['tokens_last_24h']:,} / {u['daily_limit']:,} tokens")


def page_settings() -> None:
    st.header("Settings")
    s = call("GET", "/settings")
    hs, g = s["engines"]["haystack"], s["engines"]["gemini"]
    ai = st.radio("Answers, knowledge, embeddings & transcription", ["haystack", "gemini"],
                  index=0 if s["ai_engine"] == "haystack" else 1,
                  format_func=lambda e: (f"Haystack (local) - {hs.get('chat_model', '')}, "
                                         f"{'ready' if hs.get('reachable') else 'Ollama not reachable'}")
                  if e == "haystack" else f"Gemini - {g.get('model') or 'not configured'} (uses API credits)")
    ocr = st.radio("Images & scanned pages", ["tesseract", "gemini"], index=0 if s["ocr_engine"] == "tesseract" else 1,
                   format_func=lambda e: "Tesseract only" if e == "tesseract" else "Tesseract + Gemini vision (uses API credits)")
    if (ai, ocr) != (s["ai_engine"], s["ocr_engine"]):
        if "gemini" in (ai, ocr):
            st.warning("Gemini sends content to Google and uses your API credits.")
        if st.button("Save engines", type="primary"):
            call("PUT", "/settings", json={"ai_engine": ai, "ocr_engine": ocr})
            st.success("Saved.")
            st.rerun()

    st.subheader("Account security")
    with st.form("pw", clear_on_submit=True):
        cur = st.text_input("Current password", type="password", autocomplete="current-password")
        new = st.text_input("New password", type="password", autocomplete="new-password")
        rep = st.text_input("Repeat new password", type="password", autocomplete="new-password")
        if st.form_submit_button("Change password"):
            problem = password_problem(new, st.session_state.get("email", ""))
            if problem or new != rep:
                st.error(problem or "Passwords do not match.")
            else:
                try:
                    st.session_state.token = call("POST", "/auth/password",
                                                  json={"current_password": cur, "new_password": new})["access_token"]
                    st.success("Password changed. Other devices have been signed out.")
                except ApiError as e:
                    st.error(str(e))
    st.caption(f"You are signed out automatically after {IDLE_MINUTES} minutes without activity. "
               "Sign out ends the session on every device.")


PAGES = {"Ask": page_ask, "Sources": page_sources, "Knowledge": page_knowledge, "Discoveries": page_discoveries,
         "Search": page_search, "Insights": page_insights, "Settings": page_settings}
PAGE_ICON = {"Ask": ":material/chat_bubble:", "Sources": ":material/folder_open:",
             "Knowledge": ":material/lightbulb:", "Discoveries": ":material/explore:",
             "Search": ":material/search:", "Insights": ":material/insights:", "Settings": ":material/settings:"}

THEME_CSS = """
<style>
/* full-page dark green background with a soft glow, like the reference design */
.stApp, [data-testid="stAppViewContainer"] {
  background: radial-gradient(1200px 600px at 75% 15%, rgba(46,230,166,0.14), transparent 60%),
              radial-gradient(900px 500px at 10% 90%, rgba(22,120,90,0.18), transparent 60%),
              linear-gradient(180deg, #04120E 0%, #061A14 55%, #03100C 100%) !important;
  background-attachment: fixed !important;
}
[data-testid="stHeader"], [data-testid="stBottom"], [data-testid="stBottomBlockContainer"] { background: transparent !important; }
[data-testid="stSidebar"] { background: #071712 !important; border-right: 1px solid rgba(46,230,166,0.12); }
/* sidebar menu: icon + label rows */
[data-testid="stSidebar"] button[kind="tertiary"], [data-testid="stSidebar"] button[kind="secondary"] {
  justify-content: flex-start !important; text-align: left; border-radius: 10px; padding: 0.45rem 0.7rem;
  border: none !important; font-size: 1.02rem; color: #E4F2EC;
}
[data-testid="stSidebar"] button[kind="tertiary"]:hover { background: rgba(46,230,166,0.08) !important; }
[data-testid="stSidebar"] button[kind="secondary"] { background: rgba(46,230,166,0.14) !important; color: #2EE6A6 !important; }
[data-testid="stSidebar"] button > div, [data-testid="stSidebar"] button [data-testid="stMarkdownContainer"] {
  justify-content: flex-start !important; width: 100%; text-align: left; }
[data-testid="stSidebar"] [data-testid="stVerticalBlock"] { gap: 0.12rem; }
[data-testid="stSidebar"] button p { text-align: left; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.echo-brand { font-size: 1.35rem; font-weight: 700; margin: 0.2rem 0 0.8rem 0.4rem; letter-spacing: 0.3px; }
.echo-brand span { color: #2EE6A6; }
.echo-section { font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.08em; color: #7FA89A;
  margin: 1.1rem 0 0.3rem 0.6rem; }
/* headings and accents */
h1, h2, h3 { letter-spacing: -0.3px; }
.st-key-stop_answer button:not(:disabled) { background: rgba(255,90,90,0.12) !important; color: #FF8A80 !important;
  border: 1px solid rgba(255,138,128,0.6) !important; }
[data-testid="stChatInput"] { border-radius: 14px; border: 1px solid rgba(46,230,166,0.25); }
</style>
"""


def nav_item(label: str, icon: str, page: Optional[str] = None, key: Optional[str] = None) -> bool:
    active = page is not None and st.session_state.get("page", "Ask") == page
    return st.button(label, icon=icon, key=key or "nav_" + label, width="stretch",
                     type="secondary" if active else "tertiary")


def main() -> None:
    st.markdown(THEME_CSS, unsafe_allow_html=True)
    check_idle()
    if not st.session_state.get("token") and google_logged_in():
        finish_google_signin()
    if not st.session_state.get("token"):
        login_page()
        return
    with st.sidebar:
        st.markdown('<div class="echo-brand"><span>◎</span> Echo</div>', unsafe_allow_html=True)
        if nav_item("New question", ":material/add:", key="nav_new"):
            st.session_state.page, st.session_state.conv = "Ask", None
            st.rerun()
        for name in PAGES:
            if nav_item(name, PAGE_ICON[name], page=name):
                st.session_state.page = name
                st.rerun()
    page = st.session_state.get("page", "Ask")
    try:
        PAGES[page]()
    except ApiError as e:
        st.error(str(e))
    with st.sidebar:
        st.markdown('<div class="echo-section">Account</div>', unsafe_allow_html=True)
        st.caption(st.session_state.get("email", ""))
        if nav_item("Sign out", ":material/logout:", key="nav_signout"):
            sign_out()
            st.rerun()


main()
