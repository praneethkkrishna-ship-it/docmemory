import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api.js";
import { navigate } from "../App.jsx";
import { KIND_ICON, REVIEW_LABEL, fmtDate, fmtTime, sourceLink } from "./common.jsx";

const EXAMPLES = [
  "Why did we change the Beacon battery supplier, and who decided?",
  "Have we seen Wi-Fi disconnect problems like Beacon's before? How were they fixed?",
  "Which budget lines are over plan in Q1 2026?",
  "What open action items does Mei Tanaka have?",
  "Summarise everything that happened on the Beacon program in March 2026.",
];

export default function Ask({ conversationId }) {
  const [convs, setConvs] = useState([]);
  const [messages, setMessages] = useState([]);
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  // "" = not chosen here: the server uses the engine from Settings. Never default to a paid engine.
  const [engine, setEngine] = useState("");
  const bottom = useRef();

  useEffect(() => { api.settings().then((st) => setEngine(st.ai_engine)).catch(() => {}); }, []);

  const loadConvs = useCallback(() => api.conversations().then(setConvs).catch(() => {}), []);
  useEffect(() => { loadConvs(); }, [loadConvs]);
  const loadConv = useCallback(() => conversationId
    ? api.conversation(conversationId).then((c) => setMessages(c.messages)).catch((e) => setError(e.message))
    : Promise.resolve(setMessages([])), [conversationId]);
  useEffect(() => { setError(null); loadConv(); }, [loadConv]);
  // answers are produced by a background job: poll while any message is still processing
  const pending = messages.some((m) => m.status === "processing");
  useEffect(() => {
    if (!pending) return;
    const t = setInterval(loadConv, 2500);
    return () => clearInterval(t);
  }, [pending, loadConv]);
  useEffect(() => { bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [messages, busy]);

  async function send(text) {
    const question = (text ?? q).trim();
    if (!question || busy || pending) return;
    setBusy(true); setError(null); setQ("");
    setMessages((m) => [...m, { id: "pending", role: "user", content: question }]);
    try {
      const r = await api.ask(question, conversationId, engine || null);
      if (r.conversation_id !== conversationId) {
        navigate(`/ask/${r.conversation_id}`);
        loadConvs();
      } else {
        await loadConv();
      }
    } catch (e) { setError(e.message); setMessages((m) => m.filter((x) => x.id !== "pending")); }
    finally { setBusy(false); }
  }

  async function remove(id) {
    await api.deleteConversation(id).catch(() => {});
    loadConvs();
    if (id === conversationId) navigate("/ask");
  }

  return (
    <div className="ask">
      <aside className="convs">
        <button className="ghost" onClick={() => navigate("/ask")}>+ New question</button>
        {convs.map((c) => (
          <div key={c.id} className={`conv ${c.id === conversationId ? "on" : ""}`}>
            <a href={`#/ask/${c.id}`} className="ellipsis grow" title={c.title}>{c.title}</a>
            <button className="x" title="Delete conversation" onClick={() => remove(c.id)}>×</button>
          </div>
        ))}
      </aside>
      <section className="chat">
        {messages.length === 0 && !busy && (
          <div className="welcome">
            <h2>Ask your organisation's memory</h2>
            <p className="muted">Echo answers from your documents, emails, meeting recordings and spreadsheets, and cites every claim.
              The AI (Haystack or Gemini) knows the database layout, so it can run SQL for counts, dates, owners and spreadsheet numbers, and search text for the how and why.</p>
            <div className="examples">
              {EXAMPLES.map((e) => <button key={e} className="ghost" onClick={() => send(e)}>{e}</button>)}
            </div>
          </div>
        )}
        {messages.map((m) => m.role === "user"
          ? <div key={m.id} className="msg user"><div className="bubble">{m.content}</div></div>
          : <Answer key={m.id} m={m} />)}
        {busy && <div className="msg bot"><div className="bubble muted">Starting… <span className="dots" /></div></div>}
        {error && <div className="banner error">{error}</div>}
        <div ref={bottom} />
        <form className="composer" onSubmit={(e) => { e.preventDefault(); send(); }}>
          <textarea rows={2} value={q} maxLength={4000} placeholder={conversationId ? "Ask a follow-up…" : "Ask a question…"}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }} />
          <div className="stack-tight">
            <select value={engine} onChange={(e) => setEngine(e.target.value)} title="Engine used for this question">
              {!engine && <option value="">Engine from Settings</option>}
              <option value="haystack">Haystack (local)</option>
              <option value="gemini">Gemini</option>
            </select>
            <button disabled={busy || pending || !q.trim()}>{pending ? "Answering…" : "Ask"}</button>
          </div>
        </form>
      </section>
    </div>
  );
}

const ENGINE = { haystack: "Haystack (local)", gemini: "Gemini" };

function Answer({ m }) {
  const [showTrace, setShowTrace] = useState(false);
  if (m.status === "processing") return <Processing m={m} />;
  if (m.status === "failed" || (m.error && !m.content)) {
    return (
      <div className="msg bot"><div className="bubble error-bubble">
        <b>Could not answer.</b> {m.error}
        <div className="small muted">No answer was generated, so nothing is shown in its place.</div>
      </div></div>
    );
  }
  const cites = Object.fromEntries((m.citations || []).map((c) => [c.ref, c]));
  const removed = (m.tool_calls || []).find((t) => t.tool === "citation_check");
  const trace = (m.tool_calls || []).filter((t) => t.tool !== "citation_check");
  return (
    <div className="msg bot">
      <div className="bubble">
        {m.engine && <div className="engine-tag">{ENGINE[m.engine] || m.engine}{m.model && ` · ${m.model}`}</div>}
        <RichText text={m.content} cites={cites} />
        {m.citations?.length > 0 ? (
          <div className="sources">
            <div className="muted small">Sources</div>
            {m.citations.map((c) => (
              <a key={c.ref} className="source" href={sourceLink(c.document_id, c.page_number)}>
                <span className="ref">{c.ref}</span>
                <span>{KIND_ICON[c.kind] || "📄"} <b>{c.title}</b> · {c.label}{c.start_s != null && ` (${fmtTime(c.start_s)})`}
                  {c.date && <span className="muted"> · {fmtDate(c.date)}</span>}</span>
                <span className={`pill small rs-${c.review_state}`}>{REVIEW_LABEL[c.review_state]}</span>
              </a>
            ))}
          </div>
        ) : <div className="small muted">No sources cited.</div>}
        {removed && <div className="small warn-text">Removed {removed.removed.length} citation(s) that did not match any retrieved passage.</div>}
        {trace.length > 0 && (
          <div className="trace">
            <button className="link" onClick={() => setShowTrace(!showTrace)}>
              {showTrace ? "Hide" : "Show"} how this was found ({trace.length} step{trace.length > 1 ? "s" : ""})
            </button>
            {showTrace && trace.map((t, i) => (
              <div key={i} className="step">
                <span className="pill">{t.tool}</span>{" "}
                {t.error ? <span className="error-text small">{t.error}</span> : <span className="muted small">{t.row_count ?? ""} {t.tool === "run_sql" ? "row(s)" : t.tool === "search_memory" ? "passage(s)" : ""}</span>}
                {t.query && <pre className="sql">{t.query}</pre>}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

// Minimal, safe formatter: paragraphs, "- " bullets, **bold**, and [P1] citation chips. No HTML injection.
function RichText({ text, cites }) {
  const blocks = (text || "").split(/\n{2,}/);
  return blocks.map((b, i) => {
    const lines = b.split("\n");
    if (lines.every((l) => /^\s*([-*•]|\d+\.)\s+/.test(l))) {
      return <ul key={i}>{lines.map((l, j) => <li key={j}><Inline text={l.replace(/^\s*([-*•]|\d+\.)\s+/, "")} cites={cites} /></li>)}</ul>;
    }
    return <p key={i}>{lines.map((l, j) => <React.Fragment key={j}>{j > 0 && <br />}<Inline text={l} cites={cites} /></React.Fragment>)}</p>;
  });
}

function Inline({ text, cites }) {
  const out = [];
  const re = /\*\*(.+?)\*\*|\[(P\d+(?:\s*,\s*P\d+)*)\]/g;
  let last = 0, m, k = 0;
  while ((m = re.exec(text))) {
    out.push(text.slice(last, m.index));
    if (m[1]) out.push(<b key={k++}>{m[1]}</b>);
    else m[2].split(/\s*,\s*/).forEach((r) => {
      const c = cites[r];
      out.push(c
        ? <a key={k++} className="cite" href={sourceLink(c.document_id, c.page_number)} title={`${c.title} · ${c.label}\n${c.quote}`}>{r}</a>
        : null);
    });
    last = m.index + m[0].length;
  }
  out.push(text.slice(last));
  return out;
}

function Processing({ m }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t); }, []);
  const secs = Math.max(0, Math.round((now - new Date(m.created_at).getTime()) / 1000));
  return (
    <div className="msg bot"><div className="bubble muted">
      <div className="engine-tag">{ENGINE[m.engine] || m.engine}</div>
      Searching memory and composing an answer… {secs}s <span className="dots" />
      <div className="small">This runs as a background session on the server; you can leave this page and come back.
        {m.engine === "haystack" && " Local models on CPU can take a minute or more."}</div>
      {m.error && <div className="small warn-text">{m.error}</div>}
    </div></div>
  );
}
