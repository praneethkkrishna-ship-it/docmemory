import React, { useEffect, useState } from "react";
import { api, setToken } from "../api.js";

// Mirrors the server's policy (app/security.py) so people see problems before submitting;
// the server still enforces it.
export function passwordProblem(pw, email = "") {
  if (pw.length < 10) return "At least 10 characters.";
  if (!/[A-Za-z]/.test(pw) || !/[^A-Za-z]/.test(pw)) return "Use letters and at least one digit or symbol.";
  if (new Set(pw).size < 4) return "Too simple.";
  const name = email.split("@")[0].toLowerCase();
  if (name.length >= 4 && pw.toLowerCase().includes(name)) return "Must not contain your email name.";
  return null;
}

export default function Login({ onAuthed, registration = true }) {
  const [mode, setMode] = useState("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [show, setShow] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const r = sessionStorage.getItem("echo.signout_reason");
    if (r) { setNotice(r); sessionStorage.removeItem("echo.signout_reason"); }
  }, []);

  const registering = mode === "register";
  const policy = registering && password ? passwordProblem(password, email) : null;
  const mismatch = registering && confirm && confirm !== password;

  async function submit(e) {
    e.preventDefault();
    if (registering && (policy || confirm !== password)) return;
    setBusy(true); setError(null); setNotice(null);
    try {
      const r = registering ? await api.register(email, password) : await api.login(email, password);
      setPassword(""); setConfirm("");
      setToken(r.access_token);
      onAuthed();
    } catch (err) { setError(err.message); } finally { setBusy(false); }
  }

  return (
    <div className="card narrow">
      <h1>{registering ? "Create account" : "Sign in"}</h1>
      <p className="muted">Your memory is private to your account. Enter your password to continue.</p>
      {notice && <div className="banner warn">{notice}</div>}
      <form onSubmit={submit} className="stack">
        <label>Email<input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>
        <label>Password
          <input type={show ? "text" : "password"} autoComplete={registering ? "new-password" : "current-password"}
            minLength={registering ? 10 : 1} maxLength={128} value={password}
            onChange={(e) => setPassword(e.target.value)} required />
        </label>
        {registering && (
          <>
            <label>Repeat password
              <input type={show ? "text" : "password"} autoComplete="new-password" maxLength={128} value={confirm}
                onChange={(e) => setConfirm(e.target.value)} required />
            </label>
            <div className={`small ${policy ? "error-text" : "muted"}`}>
              {policy || "At least 10 characters, with letters and a digit or symbol."}
            </div>
            {mismatch && <div className="small error-text">Passwords do not match.</div>}
          </>
        )}
        <label className="row small"><input type="checkbox" checked={show} onChange={(e) => setShow(e.target.checked)} /> Show password</label>
        {error && <div className="error-text">{error}</div>}
        <button disabled={busy || (registering && (!!policy || confirm !== password))}>
          {busy ? "…" : registering ? "Create account" : "Sign in"}
        </button>
      </form>
      {registration
        ? <button className="link" onClick={() => { setMode(registering ? "login" : "register"); setError(null); }}>
            {registering ? "Have an account? Sign in" : "No account? Create one"}
          </button>
        : <p className="muted small">New accounts are created by an administrator.</p>}
    </div>
  );
}
