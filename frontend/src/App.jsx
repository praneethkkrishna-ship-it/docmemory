import React, { useCallback, useEffect, useState } from "react";
import { api, getToken, setToken } from "./api.js";
import Login from "./views/Login.jsx";
import Ask from "./views/Ask.jsx";
import Sources from "./views/Sources.jsx";
import SourceView from "./views/SourceView.jsx";
import Knowledge from "./views/Knowledge.jsx";
import Discoveries from "./views/Discoveries.jsx";
import Search from "./views/Search.jsx";
import Insights from "./views/Insights.jsx";
import Settings from "./views/Settings.jsx";

// Minimal hash router: #/ask[/<conv>], #/sources[/<id>?page=n], #/knowledge, #/discoveries, #/search, #/insights
function parseHash() {
  const h = window.location.hash.replace(/^#/, "") || "/ask";
  const [path, query = ""] = h.split("?");
  const params = Object.fromEntries(new URLSearchParams(query));
  const parts = path.split("/").filter(Boolean);
  return { parts, params };
}

export function navigate(to) { window.location.hash = to; }

const NAV = [["ask", "Ask"], ["sources", "Sources"], ["knowledge", "Knowledge"], ["discoveries", "Discoveries"],
  ["search", "Search"], ["insights", "Insights"], ["settings", "Settings"]];

const IDLE_MINUTES = 30;

export default function App() {
  const [authed, setAuthed] = useState(!!getToken());
  const [route, setRoute] = useState(parseHash());
  const [health, setHealth] = useState(null);
  const [me, setMe] = useState(null);
  const [newDisc, setNewDisc] = useState(0);

  useEffect(() => {
    const onHash = () => setRoute(parseHash());
    const onLogout = () => setAuthed(false);
    window.addEventListener("hashchange", onHash);
    window.addEventListener("docmemory:logout", onLogout);
    api.health().then(setHealth).catch(() => setHealth({ status: "unreachable" }));
    return () => { window.removeEventListener("hashchange", onHash); window.removeEventListener("docmemory:logout", onLogout); };
  }, []);

  useEffect(() => {
    if (!authed) return;
    api.me().then(setMe).catch(() => {});
    api.system().then((sys) => setHealth((h) => ({ ...(h || {}), ...sys }))).catch(() => {});
    const poll = () => api.discoveries().then((d) => setNewDisc(d.length)).catch(() => {});
    poll();
    const t = setInterval(poll, 15000);
    return () => clearInterval(t);
  }, [authed]);

  const logout = useCallback(async (reason) => {
    try { await api.logout(); } catch { /* token may already be invalid */ }  // revokes the token on the server
    setToken(null); setAuthed(false); setMe(null);
    if (typeof reason === "string") sessionStorage.setItem("echo.signout_reason", reason);
  }, []);

  // Sign out automatically after IDLE_MINUTES without any interaction.
  useEffect(() => {
    if (!authed) return;
    let last = Date.now();
    const touch = () => { last = Date.now(); };
    const evs = ["pointerdown", "keydown", "wheel", "touchstart"];
    evs.forEach((e) => window.addEventListener(e, touch, { passive: true }));
    const t = setInterval(() => {
      if (Date.now() - last > IDLE_MINUTES * 60000) logout(`Signed out after ${IDLE_MINUTES} minutes of inactivity.`);
    }, 30000);
    return () => { clearInterval(t); evs.forEach((e) => window.removeEventListener(e, touch)); };
  }, [authed, logout]);

  let [section, id] = route.parts;
  if (section === "docs") section = "sources";
  let view;
  if (!authed) view = <Login onAuthed={() => setAuthed(true)} registration={health?.registration !== false} />;
  else if (section === "sources" && id) view = <SourceView id={id} initialPage={Number(route.params.page) || 1} />;
  else if (section === "sources") view = <Sources health={health} params={route.params} />;
  else if (section === "knowledge") view = <Knowledge params={route.params} />;
  else if (section === "discoveries") view = <Discoveries />;
  else if (section === "search") view = <Search />;
  else if (section === "insights") view = <Insights />;
  else if (section === "settings") view = <Settings />;
  else view = <Ask conversationId={id} />;

  return (
    <div className="app">
      <header className="topbar">
        <a className="brand" href="#/ask"><span className="logo">◎</span> Echo</a>
        {authed && (
          <nav>
            {NAV.map(([k, label]) => (
              <a key={k} href={`#/${k}`} className={(section || "ask") === k ? "active" : ""}>
                {label}{k === "discoveries" && newDisc > 0 && <span className="badge">{newDisc}</span>}
              </a>
            ))}
          </nav>
        )}
        <div className="spacer" />
        {authed && <span className="muted small">{me?.email}</span>}
        {authed && <button className="ghost" onClick={() => logout()} title="Signs out on all devices">Sign out</button>}
      </header>
      <ModeBanner health={health} />
      <main>{view}</main>
    </div>
  );
}

function ModeBanner({ health }) {
  if (!health) return null;
  if (health.status === "unreachable") return <div className="banner error">Backend unreachable.</div>;
  if (health.ai_mode === "demo")
    return <div className="banner warn"><b>DEMO MODE</b>: no Gemini calls are made. OCR "suggestions" are the raw text (labelled demo); transcription, knowledge extraction, discovery and Ask are disabled and say so.</div>;
  if (health.ai_mode === "unconfigured")
    return <div className="banner warn"><b>Gemini not configured</b>: choose the local Haystack engine in <a href="#/settings">Settings</a>, or set GEMINI_API_KEY and GEMINI_MODEL on the server.</div>;
  if (health.ocr === "unavailable")
    return <div className="banner warn">Tesseract OCR is not installed on the server: images and scanned pages get no raw OCR text (the Gemini OCR option still reads the image).</div>;
  return null;
}
