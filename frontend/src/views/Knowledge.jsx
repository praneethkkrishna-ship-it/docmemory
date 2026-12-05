import React, { useEffect, useState } from "react";
import { api } from "../api.js";
import { navigate } from "../App.jsx";
import { ITEM_LABEL, ItemCard } from "./common.jsx";

const KINDS = ["", "decision", "action_item", "issue", "solution", "risk", "lesson", "event", "fact"];

export default function Knowledge({ params }) {
  const [tab, setTab] = useState(params?.tab || "items");
  const [kind, setKind] = useState(params?.kind || "");
  const [q, setQ] = useState("");
  const [items, setItems] = useState(null);
  const [entities, setEntities] = useState([]);
  const [conflicts, setConflicts] = useState(null);
  const [error, setError] = useState(null);
  const entity = params?.entity;

  useEffect(() => {
    if (tab !== "items") return;
    const t = setTimeout(() => api.knowledge({ kind, q, entity_id: entity }).then(setItems).catch((e) => setError(e.message)), 200);
    return () => clearTimeout(t);
  }, [kind, q, entity, tab]);
  useEffect(() => { api.entities().then(setEntities).catch(() => {}); }, []);
  useEffect(() => { if (tab === "evolution") api.conflicts().then(setConflicts).catch((e) => setError(e.message)); }, [tab]);

  const byType = entities.reduce((acc, e) => ((acc[e.type] = acc[e.type] || []).push(e), acc), {});

  return (
    <div className="stack">
      <div className="tabs">
        <button className={tab === "items" ? "on" : ""} onClick={() => setTab("items")}>Knowledge items</button>
        <button className={tab === "evolution" ? "on" : ""} onClick={() => setTab("evolution")}>Decision evolution &amp; conflicts</button>
        <button className={tab === "entities" ? "on" : ""} onClick={() => setTab("entities")}>People, projects &amp; systems</button>
      </div>
      {error && <div className="banner error">{error}</div>}

      {tab === "items" && (
        <>
          <div className="row">
            <input className="grow" placeholder="Filter by text or owner…" value={q} onChange={(e) => setQ(e.target.value)} maxLength={100} />
            <select value={kind} onChange={(e) => setKind(e.target.value)}>
              {KINDS.map((k) => <option key={k} value={k}>{k ? ITEM_LABEL[k] : "all kinds"}</option>)}
            </select>
          </div>
          {entity && (
            <div className="row small">Showing items about <span className="chip">{params.name || "entity"}</span>
              <button className="link" onClick={() => navigate("/knowledge")}>clear</button></div>
          )}
          {items === null ? <p className="muted">Loading…</p> : items.length === 0
            ? <p className="muted">Nothing yet. Knowledge is extracted automatically after a source's text is ready.</p>
            : items.map((i) => <ItemCard key={i.id} item={i} />)}
        </>
      )}

      {tab === "evolution" && (conflicts === null ? <p className="muted">Loading…</p> : conflicts.length === 0 ? (
        <p className="muted">No changed or conflicting decisions detected yet.</p>
      ) : conflicts.map((c) => (
        <div key={c.id} className="panel">
          <div className="row"><span className={`rel rel-${c.relation}`}>{c.relation === "updates" ? "Later source changes an earlier one" : "Sources disagree"}</span></div>
          {c.explanation && <p className="item-detail">{c.explanation}</p>}
          <div className="pair">
            <div><div className="muted small">Earlier</div><ItemCard item={c.older} compact /></div>
            <div><div className="muted small">Later</div><ItemCard item={c.newer} compact /></div>
          </div>
        </div>
      )))}

      {tab === "entities" && (
        Object.keys(byType).length === 0 ? <p className="muted">No entities yet.</p> : Object.entries(byType).map(([type, list]) => (
          <div key={type}>
            <h3 className="cap">{type}s</h3>
            <div className="row">
              {list.map((e) => (
                <a key={e.id} className={`chip chip-${e.type}`} href={`#/knowledge?entity=${e.id}&name=${encodeURIComponent(e.name)}`}
                  onClick={() => setTab("items")}>{e.name} <span className="muted">{e.items}</span></a>
              ))}
            </div>
          </div>
        ))
      )}
    </div>
  );
}
