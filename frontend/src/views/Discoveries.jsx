import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api.js";
import { ItemCard, fmtDate } from "./common.jsx";

const REL = { solves: "Past solution found", similar: "Similar past situation", repeats: "This happened before",
  updates: "Earlier knowledge changed", contradicts: "Conflicts with earlier knowledge" };

export default function Discoveries() {
  const [list, setList] = useState(null);
  const [error, setError] = useState(null);
  const load = useCallback(() => api.discoveries().then(setList).catch((e) => setError(e.message)), []);
  useEffect(() => { load(); }, [load]);

  return (
    <div className="stack">
      <div>
        <h2>Forgotten knowledge</h2>
        <p className="muted">When a new source arrives, Echo compares its issues, decisions and solutions with everything already
          in memory, including other projects and teams. If an older item would help (an earlier fix, a repeated discussion, a changed
          decision), the AI explains why and it appears here.</p>
      </div>
      {error && <div className="banner error">{error}</div>}
      {list === null ? <p className="muted">Loading…</p> : list.length === 0 ? (
        <p className="muted">No discoveries yet. They appear when new sources relate to older knowledge.</p>
      ) : list.map((d) => (
        <div key={d.id} className="panel discovery">
          <div className="row">
            <span className={`rel rel-${d.relation}`}>{REL[d.relation] || d.relation}</span>
            <b className="grow">{d.headline}</b>
            <span className="muted small">{fmtDate(d.created_at)} · similarity {Math.round((d.score || 0) * 100)}%</span>
            <button className="ghost" onClick={() => api.dismissDiscovery(d.id).then(load)}>Dismiss</button>
          </div>
          <p className="item-detail">{d.explanation}</p>
          <div className="pair">
            <div><div className="muted small">New</div><ItemCard item={d.new_item} compact /></div>
            <div><div className="muted small">From memory</div><ItemCard item={d.past_item} compact /></div>
          </div>
        </div>
      ))}
    </div>
  );
}
