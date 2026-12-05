import React from "react";

export const KIND_ICON = { pdf: "📄", image: "🖼️", pptx: "📊", docx: "📝", spreadsheet: "📈", text: "📃", email: "✉️",
  mailbox: "📬", audio: "🎙️", video: "🎬" };
export const ITEM_LABEL = { decision: "Decision", action_item: "Action item", issue: "Issue", solution: "Solution",
  event: "Event", fact: "Fact", risk: "Risk", lesson: "Lesson" };
export const REVIEW_LABEL = { approved: "human-approved", ai_corrected: "AI-corrected, unreviewed", extracted: "extracted, unreviewed" };

export function StatusPill({ status, prefix }) {
  if (!status) return null;
  return <span className={`pill pill-${status}`}>{prefix}{status.replace("_", " ")}</span>;
}

export function fmtDate(v) {
  if (!v) return "";
  const d = new Date(v);
  return isNaN(d) ? String(v) : d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

export function fmtTime(s) {
  if (s == null) return "";
  s = Math.floor(s);
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

export function sourceLink(documentId, pageNumber) {
  return `#/sources/${documentId}${pageNumber ? `?page=${pageNumber}` : ""}`;
}

export function ItemCard({ item, compact }) {
  if (!item) return null;
  return (
    <div className={`item item-${item.kind}`}>
      <div className="row">
        <span className={`kind kind-${item.kind}`}>{ITEM_LABEL[item.kind] || item.kind}</span>
        <b className="grow">{item.title}</b>
        {item.status && <span className={`pill ${item.status === "superseded" ? "pill-failed" : ""}`}>{item.status}</span>}
        {item.occurred_on && <span className="muted small">{fmtDate(item.occurred_on)}</span>}
      </div>
      {!compact && item.detail && <p className="item-detail">{item.detail}</p>}
      {item.rationale && <p className="item-detail"><span className="muted">Why: </span>{item.rationale}</p>}
      {!compact && (item.owner_name || item.due_on) && (
        <div className="small muted">{item.owner_name && <>Owner: <b>{item.owner_name}</b> </>}{item.due_on && <>· due {fmtDate(item.due_on)}</>}</div>
      )}
      {!compact && item.evidence && <blockquote className="evidence">“{item.evidence}”</blockquote>}
      <div className="row small">
        {item.entities?.map((e) => (
          <a key={e.id} className={`chip chip-${e.type}`} href={`#/knowledge?entity=${e.id}&name=${encodeURIComponent(e.name)}`}>{e.name}</a>
        ))}
        <span className="grow" />
        {item.source_title && (
          <a href={sourceLink(item.document_id, pageNumberFromLabel(item))} className="small">
            ↗ {item.source_title}{item.page_label ? ` · ${item.page_label}` : ""}
          </a>
        )}
      </div>
      {!compact && item.links?.length > 0 && (
        <div className="links">
          {item.links.map((l, i) => (
            <div key={i} className="small">
              <span className={`rel rel-${l.relation}`}>{relText(l)}</span> <b>{l.item.title}</b>
              {l.explanation && <span className="muted"> — {l.explanation}</span>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function pageNumberFromLabel(item) { return item.page_number || null; }  // eslint-disable-line

export function relText(l) {
  const older = l.direction === "newer";  // this item is the newer one -> the linked item is older
  return {
    solves: older ? "solved before by" : "offers a fix for",
    similar: "similar to",
    updates: older ? "updates" : "updated by",
    contradicts: "contradicts",
    repeats: older ? "repeats" : "repeated by",
  }[l.relation] || l.relation;
}

// Render ⟪highlight⟫ markers as <mark> without using innerHTML (document text is untrusted).
export function Snippet({ text, marks = ["⟪", "⟫"] }) {
  const [open, close] = marks;
  const parts = [];
  let rest = text || "", k = 0;
  while (rest) {
    const i = rest.indexOf(open);
    if (i < 0) { parts.push(rest); break; }
    parts.push(rest.slice(0, i));
    const j = rest.indexOf(close, i);
    const end = j < 0 ? rest.length : j;
    parts.push(<mark key={k++}>{rest.slice(i + open.length, end)}</mark>);
    rest = j < 0 ? "" : rest.slice(j + close.length);
  }
  return <p className="snippet">{parts}</p>;
}
