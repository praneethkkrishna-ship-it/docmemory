import React, { useEffect, useState } from "react";
import { api } from "../api.js";
import { ITEM_LABEL, KIND_ICON } from "./common.jsx";

export default function Insights() {
  const [a, setA] = useState(null);
  const [u, setU] = useState(null);
  const [h, setH] = useState(null);
  const [st, setSt] = useState(null);
  const [schema, setSchema] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    api.analytics().then(setA).catch((e) => setError(e.message));
    api.usage().then(setU).catch(() => {});
    api.system().then(setH).catch(() => {});
    api.settings().then(setSt).catch(() => {});
  }, []);
  if (error) return <div className="banner error">{error}</div>;
  if (!a || !u) return <p className="muted">Loading…</p>;
  const pct = Math.min(100, Math.round((u.tokens_last_24h / u.daily_limit) * 100));
  return (
    <div className="stack">
      <h2>Memory</h2>
      <div className="stats">
        <Stat label="Sources" value={Object.values(a.sources_by_kind).reduce((x, y) => x + y, 0)}
          note={Object.entries(a.sources_by_kind).map(([k, n]) => `${KIND_ICON[k] || ""}${n}`).join("  ")} />
        <Stat label="Knowledge items" value={Object.values(a.items_by_kind).reduce((x, y) => x + y, 0)}
          note={Object.entries(a.items_by_kind).map(([k, n]) => `${ITEM_LABEL[k] || k} ${n}`).join(" · ")} />
        <Stat label="Open action items" value={a.open_action_items} link="#/knowledge?kind=action_item" />
        <Stat label="People, projects & systems" value={a.entities} />
        <Stat label="Discoveries" value={a.discoveries} link="#/discoveries" />
        <Stat label="Changed / conflicting" value={a.conflicts} link="#/knowledge?tab=evolution" />
      </div>
      {a.processing > 0 && <div className="banner warn">{a.processing} source(s) still processing.</div>}

      <h2>AI usage</h2>
      <div className="stats">
        <Stat label="AI calls" value={u.calls.toLocaleString()} note="Gemini + local models" />
        <Stat label="Input tokens" value={u.prompt_tokens.toLocaleString()} />
        <Stat label="Output tokens" value={u.output_tokens.toLocaleString()} />
        <Stat label="Estimated cost" value={u.cost_usd != null ? `$${u.cost_usd.toFixed(4)}` : "unknown"}
          note={u.pricing_configured ? "from configured prices" : "set GEMINI_*_USD_PER_MTOK to estimate"} />
      </div>
      <div>
        <div className="small">Last 24 h: {u.tokens_last_24h.toLocaleString()} / {u.daily_limit.toLocaleString()} tokens</div>
        <div className="meter"><div style={{ width: `${pct}%` }} /></div>
      </div>
      <table className="table compact">
        <thead><tr><th>Purpose</th><th>Calls</th><th>Tokens</th><th>Avg latency</th></tr></thead>
        <tbody>{a.ai_usage.map((r) => (
          <tr key={r.purpose}><td>{r.purpose.replace("_", " ")}</td><td className="num">{r.calls}</td>
            <td className="num">{r.tokens.toLocaleString()}{r.purpose === "embedding" && <span className="muted small"> (not reported)</span>}</td>
            <td className="num">{(r.avg_latency_ms / 1000).toFixed(1)} s</td></tr>
        ))}</tbody>
      </table>

      {h && (
        <table className="table compact">
          <tbody>
            {st && <EngineRows st={st} />}
            <tr><td>Gmail</td><td>{h.gmail}</td></tr>
            <tr><td>Database</td><td>{h.database}</td></tr>
            <tr><td>Limits</td><td className="small">{h.limits.max_upload_mb} MB/document · {h.limits.max_media_mb} MB/recording · {h.limits.max_pages_per_document} pages ·
              {" "}{h.limits.max_tokens_per_document.toLocaleString()} tokens/source · {h.limits.max_tokens_per_user_per_day.toLocaleString()} tokens/day</td></tr>
          </tbody>
        </table>
      )}

      <div>
        <button className="ghost" onClick={() => schema ? setSchema(null) : api.schema().then(setSchema)}>
          {schema ? "Hide" : "Show"} what the AI is told about the database
        </button>
        {schema && <pre className="text tall">{schema.schema + "\n" + schema.context}</pre>}
      </div>
    </div>
  );
}

function EngineRows({ st }) {
  const hs = st.engines.haystack, g = st.engines.gemini;
  const ai = st.ai_engine === "haystack"
    ? `Haystack (local) · ${hs.chat_model} · embeddings ${hs.embed_model} · speech whisper ${hs.whisper_model}` +
      (hs.reachable ? "" : " · Ollama not reachable")
    : `Gemini · ${g.model || "not configured"}${g.agent_model && g.agent_model !== g.model ? ` · agent ${g.agent_model}` : ""} · embeddings ${g.embedding_model}`;
  return (<>
    <tr><td>Your AI engine</td><td>{ai} <a className="small" href="#/settings">change</a></td></tr>
    <tr><td>Your OCR engine</td><td>{st.ocr_engine === "tesseract" ? "Tesseract only" : "Tesseract + Gemini vision"}</td></tr>
  </>);
}

function Stat({ label, value, note, link }) {
  const body = <><div className="muted small">{label}</div><div className="stat-value">{value}</div>{note && <div className="muted small">{note}</div>}</>;
  return link ? <a className="stat" href={link}>{body}</a> : <div className="stat">{body}</div>;
}
