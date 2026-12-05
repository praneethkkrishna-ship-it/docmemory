import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api.js";
import { navigate } from "../App.jsx";
import { KIND_ICON, StatusPill, fmtDate } from "./common.jsx";

const ACCEPT = ".pdf,.png,.jpg,.jpeg,.pptx,.docx,.xlsx,.xlsm,.csv,.txt,.md,.eml,.mbox,.mp3,.wav,.m4a,.flac,.ogg,.mp4,.webm";
const MEDIA = /\.(mp3|wav|m4a|flac|ogg|mp4|webm|mbox)$/i;
const KINDS = ["", "pdf", "image", "pptx", "docx", "spreadsheet", "email", "mailbox", "audio", "video", "text"];

export default function Sources({ health, params }) {
  const [docs, setDocs] = useState(null);
  const [kind, setKind] = useState("");
  const [error, setError] = useState(null);
  const [uploading, setUploading] = useState([]);
  const [drag, setDrag] = useState(false);
  const input = useRef();

  const load = useCallback(() => api.listDocuments(kind ? `?kind=${kind}` : "").then(setDocs).catch((e) => setError(e.message)), [kind]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!docs?.some((d) => ["queued", "processing"].includes(d.status) || d.knowledge_status === "processing")) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [docs, load]);

  async function uploadFiles(files) {
    const lim = health?.limits || { max_upload_mb: 20, max_media_mb: 200 };
    for (const file of files) {
      const max = MEDIA.test(file.name) ? lim.max_media_mb : lim.max_upload_mb;
      if (file.size > max * 1024 * 1024) { setError(`${file.name}: larger than ${max} MB.`); continue; }
      setUploading((u) => [...u, file.name]);
      try { await api.upload(file); setError(null); }
      catch (e) { setError(`${file.name}: ${e.message}`); }
      finally { setUploading((u) => u.filter((n) => n !== file.name)); }
    }
    load();
  }

  async function remove(doc) {
    const extra = doc.children ? ` and its ${doc.children} attachment(s)/message(s)` : "";
    if (!window.confirm(`Delete "${doc.title}"${extra}? This permanently removes the file, all text, extracted knowledge and search entries.`)) return;
    try { await api.deleteDocument(doc.id); load(); } catch (e) { setError(e.message); }
  }

  return (
    <div className="stack">
      <div className="two-col">
        <div
          className={`dropzone ${drag ? "drag" : ""}`}
          onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => { e.preventDefault(); setDrag(false); uploadFiles([...e.dataTransfer.files]); }}
          onClick={() => input.current.click()}
        >
          <input ref={input} type="file" accept={ACCEPT} multiple hidden onChange={(e) => { uploadFiles([...e.target.files]); e.target.value = ""; }} />
          <b>Drop files here</b> or click to choose
          <div className="muted small">Reports &amp; projects: PDF, PPTX, DOCX · Spreadsheets: XLSX, CSV · Images &amp; whiteboards: PNG, JPEG ·
            Email: EML, MBOX · Meeting recordings: MP3, WAV, M4A, MP4, WEBM · Notes: TXT, MD</div>
          {health?.limits && <div className="muted small">Up to {health.limits.max_upload_mb} MB per document, {health.limits.max_media_mb} MB per recording or mailbox.</div>}
          {uploading.length > 0 && <div className="small">Uploading {uploading.join(", ")}…</div>}
        </div>
        <GmailPanel flash={params?.gmail} onSynced={load} />
      </div>
      {error && <div className="banner error">{error}</div>}

      <div className="row">
        <h2 className="grow">Sources</h2>
        <select value={kind} onChange={(e) => setKind(e.target.value)}>
          {KINDS.map((k) => <option key={k} value={k}>{k ? k : "all kinds"}</option>)}
        </select>
      </div>
      {docs === null ? <p className="muted">Loading…</p> : docs.length === 0 ? (
        <p className="muted">No sources yet. Upload files or connect Gmail to start building the memory.</p>
      ) : (
        <table className="table">
          <thead><tr><th>Source</th><th>Date</th><th>Text</th><th>Knowledge</th><th>Passages</th><th /></tr></thead>
          <tbody>
            {docs.map((d) => (
              <tr key={d.id}>
                <td>
                  <a href={`#/sources/${d.id}`}>{KIND_ICON[d.kind] || "📄"} {d.title}</a>
                  <div className="muted small">
                    {d.kind}{d.source_type === "gmail" && " · from Gmail"}{d.children ? ` · ${d.children} attached` : ""}
                    {d.email?.from && ` · ${d.email.from}`}
                  </div>
                </td>
                <td className="small">{fmtDate(d.occurred_at) || <span className="muted">added {fmtDate(d.created_at)}</span>}</td>
                <td><StatusPill status={d.status} />{d.error && <div className="error-text small">{d.error}</div>}</td>
                <td><StatusPill status={d.knowledge_status} />{d.knowledge_error && <div className="error-text small">{d.knowledge_error}</div>}</td>
                <td>{d.page_count || "–"}</td>
                <td className="right">
                  <button className="ghost" onClick={() => navigate(`/sources/${d.id}`)}>Open</button>
                  <button className="ghost danger" onClick={() => remove(d)}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function GmailPanel({ flash, onSynced }) {
  const [st, setSt] = useState(null);
  const [query, setQuery] = useState("");
  const [max, setMax] = useState(50);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const load = useCallback(() => api.gmail().then((s) => { setSt(s); setQuery((q) => q || s.default_query); setMax(s.max_messages); })
    .catch((e) => setError(e.message)), []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (st?.last_job?.status !== "pending" && st?.last_job?.status !== "running") return;
    const t = setInterval(() => { load(); onSynced(); }, 3000);
    return () => clearInterval(t);
  }, [st, load, onSynced]);

  const act = async (fn) => { setBusy(true); setError(null); try { await fn(); await load(); } catch (e) { setError(e.message); } finally { setBusy(false); } };

  return (
    <div className="panel gmail">
      <div className="panel-head"><b>✉️ Gmail</b>{st?.connected && <span className="pill pill-ready">connected</span>}</div>
      {flash === "connected" && <div className="small ok-text">Gmail connected.</div>}
      {flash === "denied" && <div className="small error-text">Access was not granted.</div>}
      {flash === "error" && <div className="small error-text">Connecting Gmail failed. Try again.</div>}
      {!st ? <span className="muted small">Loading…</span> : !st.configured ? (
        <div className="small muted">Not configured on the server. An administrator must create a Google OAuth client and set
          GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET (see README → Gmail integration). Meanwhile you can upload .eml or .mbox exports.</div>
      ) : !st.connected ? (
        <>
          <div className="small muted">Read-only access. Echo imports the messages you choose; it never sends or changes email.</div>
          <button disabled={busy} onClick={() => act(async () => { const r = await api.gmailConnect(); window.location.href = r.url; })}>Connect Gmail</button>
        </>
      ) : (
        <>
          <div className="small">{st.email}{st.last_sync_at && <span className="muted"> · last sync {new Date(st.last_sync_at).toLocaleString()}</span>}</div>
          <label>Gmail search<input value={query} onChange={(e) => setQuery(e.target.value)} maxLength={500} /></label>
          <label>Max messages<input type="number" min={1} max={500} value={max} onChange={(e) => setMax(Number(e.target.value))} /></label>
          <div className="row">
            <button disabled={busy} onClick={() => act(() => api.gmailSync(query, max))}>Import now</button>
            <button className="ghost danger" disabled={busy} onClick={() => window.confirm("Disconnect Gmail? Imported emails stay until you delete them.") && act(api.gmailDisconnect)}>Disconnect</button>
          </div>
          {st.last_job && (
            <div className="small muted">Last import: {st.last_job.status}
              {st.last_job.result && ` · ${st.last_job.result.imported} new, ${st.last_job.result.already_imported} already imported`}
              {st.last_job.error && <span className="error-text"> · {st.last_job.error}</span>}</div>
          )}
        </>
      )}
      {error && <div className="small error-text">{error}</div>}
    </div>
  );
}
