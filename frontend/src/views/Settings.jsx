import React, { useEffect, useState } from "react";
import { api, setToken } from "../api.js";
import { passwordProblem } from "./Login.jsx";

export default function Settings() {
  const [st, setSt] = useState(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState(null);
  useEffect(() => { api.settings().then(setSt).catch((e) => setError(e.message)); }, []);

  async function save(ai_engine, ocr_engine) {
    setSaving(true); setError(null); setSaved(false);
    try { setSt(await api.saveSettings(ai_engine, ocr_engine)); setSaved(true); }
    catch (e) { setError(e.message); } finally { setSaving(false); }
  }
  if (error && !st) return <div className="banner error">{error}</div>;
  if (!st) return <p className="muted">Loading…</p>;
  const g = st.engines.gemini, h = st.engines.haystack, t = st.engines.tesseract;

  return (
    <div className="stack">
      <div>
        <h2>AI engines</h2>
        <p className="muted">Choose which engine Echo uses. Changes apply to new uploads and new questions; use
          “Re-analyse” on a source to reprocess it with the other engine. You can also pick the engine per question in Ask.</p>
      </div>

      <section className="panel">
        <b>Answers, knowledge extraction, embeddings &amp; meeting transcription</b>
        <div className="choices">
          <Choice on={st.ai_engine === "haystack"} disabled={saving} onClick={() => save("haystack", st.ocr_engine)}
            title="Haystack (local)" ok={h.reachable && h.chat_model_ready && h.embed_model_ready}
            status={!h.reachable ? `Ollama not reachable at ${h.url}` :
              !h.chat_model_ready ? `Run: ollama pull ${h.chat_model}` :
              !h.embed_model_ready ? `Run: ollama pull ${h.embed_model}` : `Ollama ready · ${h.chat_model}`}>
            Haystack pipelines on your own server: Ollama LLM ({h.chat_model || "not set"}) with tool calling for SQL and search,
            Ollama embeddings ({h.embed_model}), and Whisper ({h.whisper_model}) for recordings{!h.whisper_available && " — not installed"}.
            No data leaves your infrastructure and there is no per-request cost. Slower on CPU; Whisper does not label speakers.
          </Choice>
          <Choice on={st.ai_engine === "gemini"} disabled={saving} onClick={() => save("gemini", st.ocr_engine)}
            title="Gemini (Google API)" ok={g.available}
            status={g.available ? `Configured · ${g.model}` : g.mode === "demo" ? "DEMO_MODE is on" : "GEMINI_API_KEY / GEMINI_MODEL not set"}>
            Google Gemini for answers ({g.agent_model || "—"}), knowledge extraction, {g.embedding_model} embeddings and speaker-labelled
            transcription. Higher quality and faster, but content is sent to Google and requests count against your quota.
          </Choice>
        </div>
      </section>

      <section className="panel">
        <b>Reading images and scanned pages</b>
        <div className="choices">
          <Choice on={st.ocr_engine === "tesseract"} disabled={saving} onClick={() => save(st.ai_engine, "tesseract")}
            title="Tesseract only" ok={t.available} status={t.available ? "Installed" : "Tesseract not installed on the server"}>
            Local OCR. The recognised text is used as-is (you can still correct and approve it by hand). Free, private; weaker on handwriting.
          </Choice>
          <Choice on={st.ocr_engine === "gemini"} disabled={saving} onClick={() => save(st.ai_engine, "gemini")}
            title="Tesseract + Gemini vision" ok={g.available} status={g.available ? `Configured · ${g.model}` : "Gemini not available"}>
            Tesseract runs first, then Gemini reads the page image and proposes a corrected text (shown separately for review).
            Much better on handwriting and poor scans; one Gemini request per page.
          </Choice>
        </div>
      </section>
      {saved && <div className="small ok-text">Saved.</div>}
      {error && <div className="banner error">{error}</div>}
      <PasswordChange />
    </div>
  );
}

function PasswordChange() {
  const [cur, setCur] = useState("");
  const [pw, setPw] = useState("");
  const [rep, setRep] = useState("");
  const [msg, setMsg] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const problem = pw ? passwordProblem(pw) : null;
  async function submit(e) {
    e.preventDefault();
    if (problem || pw !== rep) return;
    setBusy(true); setMsg(null); setErr(null);
    try {
      const r = await api.changePassword(cur, pw);
      setToken(r.access_token);
      setCur(""); setPw(""); setRep("");
      setMsg("Password changed. Other devices have been signed out.");
    } catch (e2) { setErr(e2.message); } finally { setBusy(false); }
  }
  return (
    <section className="card">
      <h2>Account security</h2>
      <form onSubmit={submit} className="stack narrow-form">
        <label>Current password<input type="password" autoComplete="current-password" value={cur} onChange={(e) => setCur(e.target.value)} required /></label>
        <label>New password<input type="password" autoComplete="new-password" maxLength={128} value={pw} onChange={(e) => setPw(e.target.value)} required /></label>
        <label>Repeat new password<input type="password" autoComplete="new-password" maxLength={128} value={rep} onChange={(e) => setRep(e.target.value)} required /></label>
        <div className={`small ${problem ? "error-text" : "muted"}`}>{problem || "At least 10 characters, with letters and a digit or symbol."}</div>
        {rep && rep !== pw && <div className="small error-text">Passwords do not match.</div>}
        <div><button disabled={busy || !!problem || pw !== rep || !cur}>{busy ? "…" : "Change password"}</button></div>
        {msg && <div className="small ok-text">{msg}</div>}
        {err && <div className="small error-text">{err}</div>}
      </form>
      <p className="muted small">You are signed out automatically after 30 minutes without activity. “Sign out” ends the session on every device.</p>
    </section>
  );
}

function Choice({ on, title, status, ok, children, onClick, disabled }) {
  return (
    <button type="button" className={`choice ${on ? "on" : ""}`} onClick={onClick} disabled={disabled} aria-pressed={on}>
      <div className="row"><span className="radio">{on ? "●" : "○"}</span><b className="grow">{title}</b>
        <span className={`pill small ${ok ? "pill-ready" : "pill-failed"}`}>{status}</span></div>
      <div className="small muted">{children}</div>
    </button>
  );
}
