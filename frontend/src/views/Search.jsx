import React, { useState } from "react";
import { api } from "../api.js";
import { KIND_ICON, REVIEW_LABEL, Snippet, fmtDate, sourceLink } from "./common.jsx";

export default function Search() {
  const [q, setQ] = useState("");
  const [mode, setMode] = useState("keyword");
  const [res, setRes] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  async function run(e) {
    e.preventDefault();
    if (!q.trim()) return;
    setBusy(true); setError(null);
    try { setRes(await api.search(q.trim(), 20, mode)); } catch (err) { setError(err.message); } finally { setBusy(false); }
  }

  return (
    <div className="stack">
      <form onSubmit={run} className="row">
        <input className="grow" autoFocus placeholder='Search all sources, e.g. roaming threshold, "Ampere Energy", -draft'
          value={q} onChange={(e) => setQ(e.target.value)} maxLength={300} />
        <select value={mode} onChange={(e) => setMode(e.target.value)}>
          <option value="keyword">Keyword (PostgreSQL full-text)</option>
          <option value="hybrid">Hybrid (keyword + meaning)</option>
        </select>
        <button disabled={busy}>Search</button>
      </form>
      <p className="muted small">Keyword search works without AI. Hybrid adds embeddings from your AI engine to find passages with the same meaning in different words.
        Each result shows whether its text was human-approved.</p>
      {error && <div className="banner error">{error}</div>}
      {res?.note && <div className="banner warn">{res.note}</div>}
      {res && (
        <div className="stack">
          <div className="muted small">{res.results.length} result(s) in {res.took_ms} ms</div>
          {res.results.map((r) => (
            <a key={r.page_id} className="result" href={sourceLink(r.document_id, r.page_number)}>
              <div className="row">
                <b className="grow ellipsis">{KIND_ICON[r.kind]} {r.title}</b>
                <span className="muted small">{r.label || `page ${r.page_number}`}{(r.occurred_at || r.date) && ` · ${fmtDate(r.occurred_at || r.date)}`}</span>
                <span className={`pill small rs-${r.review_state}`}>{REVIEW_LABEL[r.review_state]}</span>
              </div>
              <Snippet text={r.snippet} marks={res.highlight} />
            </a>
          ))}
        </div>
      )}
    </div>
  );
}
