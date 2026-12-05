import React, { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api.js";
import { ItemCard, KIND_ICON, StatusPill, fmtDate, fmtTime } from "./common.jsx";

const SOURCE_LABEL = {
  pdf_text: "Embedded PDF text",
  ocr: "Tesseract OCR",
  ocr_unavailable: "OCR unavailable (Tesseract not installed)",
  pptx: "Slide text and speaker notes", docx: "Word document text", spreadsheet: "Spreadsheet preview",
  text: "Plain text", email: "Email body", transcript: "Transcription of the recording",
};

export default function SourceView({ id, initialPage }) {
  const [doc, setDoc] = useState(null);
  const [pageNum, setPageNum] = useState(initialPage);
  const [tab, setTab] = useState("text");
  const [error, setError] = useState(null);

  const load = useCallback(() => api.getDocument(id).then(setDoc).catch((e) => setError(e.message)), [id]);
  useEffect(() => { load(); setPageNum(initialPage); }, [load, initialPage]);
  useEffect(() => {
    if (!doc || !(["queued", "processing"].includes(doc.status) || doc.knowledge_status === "processing")) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [doc, load]);

  if (error) return <div className="banner error">{error}</div>;
  if (!doc) return <p className="muted">Loading…</p>;
  const summary = doc.pages.find((p) => p.page_number === pageNum) || doc.pages[0];
  const reanalyse = () => api.reanalyse(doc.id).then(load).catch((e) => setError(e.message));

  return (
    <div className="stack">
      <div className="row">
        <a href={doc.parent_id ? `#/sources/${doc.parent_id}` : "#/sources"} className="muted">← {doc.parent_id ? "Parent" : "Sources"}</a>
        <h2 className="grow ellipsis">{KIND_ICON[doc.kind]} {doc.title}</h2>
        <StatusPill status={doc.status} prefix="text: " />
        <StatusPill status={doc.knowledge_status} prefix="knowledge: " />
        {doc.status === "ready" && ["done", "failed"].includes(doc.knowledge_status) &&
          <button className="ghost" onClick={reanalyse} title="Re-run knowledge extraction (e.g. after approving corrected text)">Re-analyse</button>}
      </div>
      <SourceMeta doc={doc} />
      {doc.error && <div className="banner warn">{doc.error}</div>}
      {doc.knowledge_error && <div className="banner error"><b>Knowledge extraction:</b> {doc.knowledge_error}</div>}
      {(doc.kind === "audio" || doc.kind === "video") && <MediaPlayer doc={doc} />}

      <div className="tabs">
        <button className={tab === "text" ? "on" : ""} onClick={() => setTab("text")}>Text ({doc.pages.length})</button>
        <button className={tab === "knowledge" ? "on" : ""} onClick={() => setTab("knowledge")}>Knowledge</button>
        {doc.datasets.length > 0 && <button className={tab === "data" ? "on" : ""} onClick={() => setTab("data")}>Data ({doc.datasets.length})</button>}
        {doc.children_list.length > 0 && <button className={tab === "children" ? "on" : ""} onClick={() => setTab("children")}>
          {doc.kind === "mailbox" ? "Messages" : "Attachments"} ({doc.children_list.length})</button>}
      </div>

      {tab === "text" && (doc.pages.length === 0 ? (
        <p className="muted">{doc.status === "failed" ? "No text could be extracted." : doc.kind === "mailbox" ? "A mailbox has no text of its own: see Messages." : "Extracting…"}</p>
      ) : (
        <>
          <div className="pager">
            {doc.pages.map((p) => (
              <button key={p.id} className={`pagebtn ${p.page_number === summary.page_number ? "current" : ""} st-${p.status}`}
                onClick={() => { setPageNum(p.page_number); window.history.replaceState(null, "", `#/sources/${id}?page=${p.page_number}`); }}
                title={`${p.label} · ${p.status}`}>
                {shortLabel(p)}{p.approved ? " ✓" : ""}
              </button>
            ))}
          </div>
          <PageEditor key={summary.id} pageId={summary.id} onChange={load} />
        </>
      ))}
      {tab === "knowledge" && <DocKnowledge doc={doc} />}
      {tab === "data" && doc.datasets.map((ds) => <DatasetTable key={ds.id} ds={ds} />)}
      {tab === "children" && (
        <table className="table compact">
          <tbody>{doc.children_list.map((c) => (
            <tr key={c.id}><td><a href={`#/sources/${c.id}`}>{KIND_ICON[c.kind]} {c.title}</a></td>
              <td className="small">{fmtDate(c.occurred_at)}</td><td><StatusPill status={c.status} /></td><td><StatusPill status={c.knowledge_status} /></td></tr>
          ))}</tbody>
        </table>
      )}
    </div>
  );
}

function shortLabel(p) {
  if (p.start_s != null) return fmtTime(p.start_s);
  const l = p.label || `Page ${p.page_number}`;
  return l.length > 22 ? l.slice(0, 20) + "…" : l;
}

function SourceMeta({ doc }) {
  return (
    <div className="meta small">
      {doc.occurred_at && <span>📅 {fmtDate(doc.occurred_at)}</span>}
      {doc.email && <>
        {doc.email.from && <span><b>From</b> {doc.email.from}</span>}
        {doc.email.to && <span><b>To</b> {doc.email.to}</span>}
      </>}
      {doc.duration_s && <span>⏱ {fmtTime(doc.duration_s)}</span>}
      {doc.meta?.speakers && <span>🗣 {doc.meta.speakers.join(", ")}</span>}
      <span className="muted">{doc.filename} · {(doc.size_bytes / 1024).toFixed(0)} KB · {doc.tokens_used.toLocaleString()} AI tokens</span>
      {doc.summary && <p className="summary">{doc.summary}</p>}
    </div>
  );
}

function MediaPlayer({ doc }) {
  const [url, setUrl] = useState(null);
  useEffect(() => {
    let u;
    api.sourceFile(doc.id).then((b) => { u = URL.createObjectURL(b); setUrl(u); }).catch(() => {});
    return () => u && URL.revokeObjectURL(u);
  }, [doc.id]);
  if (!url) return null;
  return doc.kind === "video" ? <video src={url} controls className="media" /> : <audio src={url} controls className="media" />;
}

function DocKnowledge({ doc }) {
  const [items, setItems] = useState(null);
  useEffect(() => { api.docKnowledge(doc.id).then(setItems).catch(() => setItems([])); }, [doc.id, doc.knowledge_status]);
  if (doc.knowledge_status === "processing" || doc.knowledge_status === "pending") return <p className="muted">Extracting knowledge…</p>;
  if (!items) return <p className="muted">Loading…</p>;
  if (items.length === 0) return <p className="muted">No decisions, actions, issues or facts were extracted from this source.</p>;
  return <div className="stack">{items.map((i) => <ItemCard key={i.id} item={i} />)}</div>;
}

function DatasetTable({ ds }) {
  const [data, setData] = useState(null);
  useEffect(() => { api.datasetRows(ds.id, 0, 200).then(setData).catch(() => {}); }, [ds.id]);
  return (
    <div className="panel">
      <div className="panel-head"><b>{ds.sheet_name}</b><span className="muted small">{ds.row_count} rows · queryable by Ask via SQL</span></div>
      <div className="scroll-x">
        <table className="table compact">
          <thead><tr>{ds.columns.map((c) => <th key={c.name}>{c.name} <span className="muted">{c.type}</span></th>)}</tr></thead>
          <tbody>{data?.rows.map((r, i) => <tr key={i}>{ds.columns.map((c) => <td key={c.name} className={c.type === "number" ? "num" : ""}>{r[c.name] == null ? "" : String(r[c.name])}</td>)}</tr>)}</tbody>
        </table>
      </div>
    </div>
  );
}

function PageEditor({ pageId, onChange }) {
  const [page, setPage] = useState(null);
  const [img, setImg] = useState(null);
  const [draft, setDraft] = useState("");
  const [tab, setTab] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    try {
      const p = await api.getPage(pageId);
      setPage(p);
      return p;
    } catch (e) { setError(e.message); }
  }, [pageId]);

  useEffect(() => {
    let url;
    load().then((p) => { if (p) setDraft(p.approved_text ?? p.ai_text ?? p.raw_text ?? ""); });
    api.getPage(pageId).then((p) => p.has_image && api.pageImage(pageId).then((b) => { url = URL.createObjectURL(b); setImg(url); })).catch(() => {});
    return () => url && URL.revokeObjectURL(url);
  }, [pageId, load]);

  // poll while AI is running; seed the draft once the suggestion arrives
  useEffect(() => {
    if (!page || !["extracted", "suggesting"].includes(page.status)) return;
    const t = setInterval(async () => {
      const p = await load();
      if (p && p.ai_text != null && page.ai_text == null && page.approved_text == null) setDraft(p.ai_text);
      if (p && p.status !== page.status) onChange();
    }, 2000);
    return () => clearInterval(t);
  }, [page, load, onChange]);

  if (!page) return error ? <div className="banner error">{error}</div> : <p className="muted">Loading page…</p>;

  const act = async (fn) => {
    setBusy(true); setError(null);
    try { const p = await fn(); setPage(p); onChange(); } catch (e) { setError(e.message); } finally { setBusy(false); }
  };
  const dirty = draft !== (page.approved_text ?? "");
  const aiStep = page.ai_text != null || page.ai_error != null || ["extracted", "suggesting", "suggested", "ai_failed"].includes(page.status);
  const curTab = tab || (aiStep ? "ai" : "raw");

  return (
    <div className={page.has_image ? "editor" : "editor single"}>
      {page.has_image && (
        <section className="panel image-panel">
          <div className="panel-head"><b>{page.label || `Page ${page.page_number}`}</b><span className="muted small">source image</span></div>
          {img ? <img src={img} alt={page.label || `Page ${page.page_number}`} /> : <div className="muted">Loading image…</div>}
        </section>
      )}

      <section className="panel">
        <div className="tabs">
          <button className={curTab === "raw" ? "on" : ""} onClick={() => setTab("raw")}>1 · {page.raw_source === "transcript" ? "Transcript" : "Extracted text"}</button>
          {aiStep && <>
            <button className={curTab === "ai" ? "on" : ""} onClick={() => setTab("ai")}>
              2 · AI correction {page.ai_is_demo && <span className="pill pill-demo">demo</span>}
            </button>
            <button className={curTab === "diff" ? "on" : ""} onClick={() => setTab("diff")} disabled={page.ai_text == null}>Changes</button>
          </>}
        </div>

        {curTab === "raw" && (
          <div>
            <div className="muted small">
              {SOURCE_LABEL[page.raw_source] || page.raw_source}
              {page.ocr_confidence != null && ` · mean OCR confidence ${page.ocr_confidence}%`}
            </div>
            <pre className="text">{page.raw_text || <span className="muted">(no raw text)</span>}</pre>
          </div>
        )}
        {curTab === "ai" && (
          <div>
            {page.status === "suggesting" || (page.status === "extracted" && !page.ai_error) ? (
              <p className="muted">Waiting for AI suggestion…{page.ai_error && <span className="error-text"> {page.ai_error}</span>}</p>
            ) : page.ai_error ? (
              <div className="banner error">
                <div><b>AI suggestion failed.</b> {page.ai_error}</div>
                <div className="small">No substitute text was generated. You can still approve the raw text or edit it by hand.</div>
                <button disabled={busy} onClick={() => act(() => api.retryAi(page.id))}>Retry AI</button>
              </div>
            ) : (
              <>
                <div className="muted small">Model: {page.ai_model}{page.ai_is_demo && " (DEMO MODE: no AI call made)"}</div>
                {page.ai_summary && <p className="summary">{page.ai_summary}</p>}
                {page.ai_tags?.length > 0 && <div className="tags">{page.ai_tags.map((t) => <span key={t} className="tag">{t}</span>)}</div>}
                <pre className="text">{page.ai_text}</pre>
              </>
            )}
          </div>
        )}
        {curTab === "diff" && page.ai_text != null && <WordDiff a={page.raw_text || ""} b={page.ai_text} />}

        <div className="panel-head approved-head">
          <b>{aiStep ? "3" : "2"} · Human-approved text</b>
          {page.approved_at
            ? <span className="pill pill-approved">approved {new Date(page.approved_at).toLocaleString()}</span>
            : <span className="pill">not reviewed · indexed and cited as unreviewed</span>}
        </div>
        <div className="row small">
          <span className="muted">Start from:</span>
          <button className="ghost" onClick={() => setDraft(page.raw_text || "")}>raw</button>
          {aiStep && <button className="ghost" disabled={page.ai_text == null} onClick={() => setDraft(page.ai_text || "")}>AI correction</button>}
          {page.approved_text != null && <button className="ghost" onClick={() => setDraft(page.approved_text)}>approved</button>}
        </div>
        <textarea value={draft} onChange={(e) => setDraft(e.target.value)} rows={12} spellCheck />
        {error && <div className="error-text">{error}</div>}
        <div className="row">
          <button disabled={busy || !draft.trim() || (!dirty && page.approved_text != null)} onClick={() => act(() => api.approve(page.id, draft))}>
            {page.approved_text != null ? "Save & re-approve" : "Approve & index"}
          </button>
          {page.approved_text != null && <button className="ghost" disabled={busy} onClick={() => act(() => api.unapprove(page.id))}>Revoke approval</button>}
        </div>
      </section>
    </div>
  );
}

// Word-level diff (LCS) between raw and AI text, capped for performance.
function WordDiff({ a, b }) {
  const ops = useMemo(() => {
    const A = a.split(/(\s+)/).filter(Boolean).slice(0, 1500);
    const B = b.split(/(\s+)/).filter(Boolean).slice(0, 1500);
    const n = A.length, m = B.length;
    const dp = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
    for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
      dp[i][j] = A[i] === B[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    const out = []; let i = 0, j = 0;
    while (i < n && j < m) {
      if (A[i] === B[j]) { out.push(["=", A[i]]); i++; j++; }
      else if (dp[i + 1][j] >= dp[i][j + 1]) out.push(["-", A[i++]]);
      else out.push(["+", B[j++]]);
    }
    while (i < n) out.push(["-", A[i++]]);
    while (j < m) out.push(["+", B[j++]]);
    return out;
  }, [a, b]);
  return (
    <div>
      <div className="muted small"><del>removed from raw</del> · <ins>added by AI</ins></div>
      <pre className="text">{ops.map(([op, t], k) => op === "=" ? t : op === "-" ? <del key={k}>{t}</del> : <ins key={k}>{t}</ins>)}</pre>
    </div>
  );
}
