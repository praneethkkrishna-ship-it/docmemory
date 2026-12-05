// Thin API client. The JWT lives in sessionStorage (cleared when the tab closes).
// The browser never sees GEMINI_API_KEY or any server credential.
const TOKEN_KEY = "echo.token";

export function getToken() {
  try { return sessionStorage.getItem(TOKEN_KEY); } catch { return null; }
}
export function setToken(t) {
  try { t ? sessionStorage.setItem(TOKEN_KEY, t) : sessionStorage.removeItem(TOKEN_KEY); } catch { /* ignore */ }
}

export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function request(path, { method = "GET", body, form, raw } = {}) {
  const headers = {};
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  let payload;
  if (form) payload = form;
  else if (body !== undefined) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
  const res = await fetch(`/api${path}`, { method, headers, body: payload });
  if (res.status === 401 && token) { setToken(null); window.dispatchEvent(new Event("docmemory:logout")); }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      if (typeof j.detail === "string") msg = j.detail;
      else if (Array.isArray(j.detail)) msg = j.detail.map((d) => d.msg).join("; ");
    } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  if (raw) return res.blob();
  return res.status === 204 ? null : res.json();
}

export const api = {
  health: () => request("/health"),
  system: () => request("/system"),
  logout: () => request("/auth/logout", { method: "POST" }),
  changePassword: (current_password, new_password) =>
    request("/auth/password", { method: "POST", body: { current_password, new_password } }),
  register: (email, password) => request("/auth/register", { method: "POST", body: { email, password } }),
  login: (email, password) => request("/auth/login", { method: "POST", body: { email, password } }),
  me: () => request("/me"),
  // sources
  listDocuments: (params = "") => request(`/documents${params}`),
  getDocument: (id) => request(`/documents/${id}`),
  upload: (file) => { const f = new FormData(); f.append("file", file); return request("/documents", { method: "POST", form: f }); },
  deleteDocument: (id) => request(`/documents/${id}`, { method: "DELETE" }),
  reanalyse: (id) => request(`/documents/${id}/reanalyse`, { method: "POST" }),
  docKnowledge: (id) => request(`/documents/${id}/knowledge`),
  sourceFile: (id) => request(`/documents/${id}/source`, { raw: true }),
  datasetRows: (id, offset = 0, limit = 100) => request(`/datasets/${id}/rows?offset=${offset}&limit=${limit}`),
  getPage: (id) => request(`/pages/${id}`),
  pageImage: (id) => request(`/pages/${id}/image`, { raw: true }),
  approve: (id, text) => request(`/pages/${id}/approve`, { method: "POST", body: { text } }),
  unapprove: (id) => request(`/pages/${id}/unapprove`, { method: "POST" }),
  retryAi: (id) => request(`/pages/${id}/retry-ai`, { method: "POST" }),
  // retrieval
  search: (q, limit = 10, mode = "keyword") => request("/search", { method: "POST", body: { q, limit, mode } }),
  ask: (question, conversation_id, engine) => request("/ask", { method: "POST", body: { question, conversation_id, engine } }),
  settings: () => request("/settings"),
  saveSettings: (ai_engine, ocr_engine) => request("/settings", { method: "PUT", body: { ai_engine, ocr_engine } }),
  conversations: () => request("/conversations"),
  conversation: (id) => request(`/conversations/${id}`),
  deleteConversation: (id) => request(`/conversations/${id}`, { method: "DELETE" }),
  schema: () => request("/schema"),
  // knowledge
  knowledge: (params = {}) => request(`/knowledge?${new URLSearchParams(Object.entries(params).filter(([, v]) => v))}`),
  entities: () => request("/entities"),
  conflicts: () => request("/conflicts"),
  discoveries: () => request("/discoveries"),
  dismissDiscovery: (id) => request(`/discoveries/${id}/dismiss`, { method: "POST" }),
  analytics: () => request("/analytics"),
  usage: () => request("/usage"),
  // gmail
  gmail: () => request("/gmail"),
  gmailConnect: () => request("/gmail/connect", { method: "POST" }),
  gmailSync: (query, max_messages) => request("/gmail/sync", { method: "POST", body: { query, max_messages } }),
  gmailDisconnect: () => request("/gmail", { method: "DELETE" }),
};
