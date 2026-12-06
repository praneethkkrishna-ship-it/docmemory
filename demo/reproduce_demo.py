"""Reproducible Echo demo: one command, from an empty account to checked answers.

    python demo/reproduce_demo.py                          # local backend, local engine (Haystack + Ollama)
    python demo/reproduce_demo.py --base https://<backend-url> --engine gemini

What it does, against a running Echo backend (real API, real engines, nothing mocked):
  1. creates a brand-new account, so the run starts from an empty memory (or uses ECHO_EMAIL / ECHO_PASSWORD)
  2. uploads the Northwind Robotics sample (sample_data/northwind: PDF, PowerPoint, Word, Excel, scanned
     whiteboard photo, e-mail, mailbox, meeting recording)
  3. waits until every file is extracted, transcribed or OCR'd and searchable
  4. asks the demo questions through eval/echo_eval.py and checks every answer for the required facts and the
     expected cited source
  5. writes the answers and the pass/fail table to demo/results/ (echo_<engine>.md and .json)

Only the Python standard library is needed. The new account's e-mail and password are written to
demo/demo_account.txt (not committed), so you can sign in to the app afterwards and look at the same data.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "sample_data" / "northwind"
OUT = Path(__file__).resolve().parent / "results"
ACCOUNT_FILE = Path(__file__).resolve().parent / "demo_account.txt"
# The demo questions (ids from eval/echo_questions.json): one per source type plus the two "aha" moments
# (forgotten Wi-Fi fix, reversed supplier decision) and one question the memory cannot answer.
DEMO_QUESTIONS = "f1,t1,s1,e1,d1,o1,u1"
DONE = {"ready", "failed", "rejected"}


def request(base, method, path, token=None, body=None, files=None, timeout=300):
    headers, data = {}, None
    if files:
        boundary = uuid.uuid4().hex
        name, content = files
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        data = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
                f"Content-Type: {mime}\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(base + "/api" + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        raise SystemExit(f"{method} {path} failed: HTTP {e.code} {detail}") from None


def step(n, text):
    print(f"\n[{n}/5] {text}", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default=os.environ.get("ECHO_URL", "http://localhost:8000"),
                    help="backend URL (default http://localhost:8000; Docker: http://localhost:8080)")
    ap.add_argument("--engine", choices=["haystack", "gemini"], default="haystack",
                    help="haystack = local Ollama model (default, no API cost); gemini = Google Gemini")
    ap.add_argument("--questions", default=DEMO_QUESTIONS, help="question ids from eval/echo_questions.json, or 'all'")
    ap.add_argument("--ingest-timeout", type=int, default=3600, help="seconds to wait for the files to be processed")
    ap.add_argument("--answer-timeout", type=int, default=900, help="seconds to wait per answer")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    step(1, f"Checking the backend at {base}")
    health = request(base, "GET", "/health")
    print(f"      ok: registration={'open' if health.get('registration') else 'closed'}, ocr={health.get('ocr')}")

    email, pw = os.environ.get("ECHO_EMAIL"), os.environ.get("ECHO_PASSWORD")
    if email and pw:
        token = request(base, "POST", "/auth/login", body={"email": email, "password": pw})["access_token"]
        print(f"      signed in as the account in ECHO_EMAIL")
    else:
        if not health.get("registration"):
            raise SystemExit("Sign-up is closed on this backend: set ECHO_EMAIL and ECHO_PASSWORD for an existing account.")
        email = f"demo-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}@example.com"
        pw = "Demo-" + secrets.token_urlsafe(12)
        token = request(base, "POST", "/auth/register", body={"email": email, "password": pw})["access_token"]
        ACCOUNT_FILE.write_text(f"email={email}\npassword={pw}\n", encoding="utf-8")
        print(f"      created a fresh account {email} (password saved in {ACCOUNT_FILE.relative_to(ROOT)})")

    files = sorted(p for p in SAMPLE.iterdir() if p.is_file())
    if not files:
        raise SystemExit(f"No sample files in {SAMPLE}. Run: python sample_data/make_sample.py")
    existing = {d["filename"] for d in request(base, "GET", "/documents", token)}
    step(2, f"Uploading {len(files)} sample files from sample_data/northwind")
    for p in files:
        if p.name in existing:
            print(f"      = {p.name} (already in this account)")
            continue
        d = request(base, "POST", "/documents", token, files=(p.name, p.read_bytes()))
        print(f"      + {p.name:42} {d['kind']}")

    step(3, "Waiting until every file is extracted, transcribed or OCR'd (the recording takes longest)")
    t0, last = time.time(), None
    while True:
        docs = request(base, "GET", "/documents?include_children=true", token)
        busy = [d for d in docs if d["status"] not in DONE]
        line = f"      {len(docs) - len(busy)}/{len(docs)} ready ({int(time.time() - t0)} s)"
        if line.split(" (")[0] != last:
            print(line, flush=True)
            last = line.split(" (")[0]
        if not busy:
            break
        if time.time() - t0 > args.ingest_timeout:
            raise SystemExit("Timed out waiting for: " + ", ".join(f"{d['filename']} ({d['status']})" for d in busy))
        time.sleep(5)
    for d in docs:
        if d["status"] != "ready":
            print(f"      ! {d['filename']}: {d['status']} {d.get('error') or ''}")
    time.sleep(20)  # let the last passages finish embedding for semantic search

    step(4, f"Asking the demo questions with the {args.engine} engine and checking each answer")
    env = dict(os.environ, ECHO_EMAIL=email, ECHO_PASSWORD=pw, PYTHONIOENCODING="utf-8")
    cmd = [sys.executable, str(ROOT / "eval" / "echo_eval.py"), "--engine", args.engine, "--base", base,
           "--out", str(OUT), "--timeout", str(args.answer_timeout)]
    if args.questions != "all":
        cmd += ["--only", args.questions]
    rc = subprocess.call(cmd, env=env)
    if rc:
        raise SystemExit(rc)

    step(5, "Writing the report")
    data = json.loads((OUT / f"echo_{args.engine}.json").read_text(encoding="utf-8"))
    s, rows = data["summary"], data["rows"]
    md = OUT / f"echo_{args.engine}.md"
    with md.open("a", encoding="utf-8") as f:
        f.write("\n## Answers\n")
        for r in rows:
            f.write(f"\n### {r['id']}: {r['question']}\n\n**{'PASS' if r['passed'] else 'FAIL'}** "
                    f"({r['status']}, {r['latency_s']} s). Cited: {', '.join(r['cited']) or 'nothing'}\n\n"
                    + "\n".join("> " + ln for ln in (r["answer"] or r.get("error") or "(no answer)").splitlines())
                    + "\n")
    print(f"\n      {s['passed']}/{s['questions']} questions passed. Full answers: {md.relative_to(ROOT)}")
    print(f"      Sign in to the app with {email} to see the same sources, knowledge and answers.")


if __name__ == "__main__":
    main()
