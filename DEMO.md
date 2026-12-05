# Echo demo script (about 7 minutes)

**Before you start (10 minutes ahead)**

- The backend is running on the laptop (`http://localhost:8000` opens) and the Cloudflare tunnel is up.
- The laptop is plugged in, awake and online.
- Open the Streamlit Cloud app and sign in. Keep `http://localhost:8000` open in a second tab as a backup.
- The answers below are already in **Ask → previous questions**. Local answers take a few minutes on CPU, so
  show the saved ones and only ask one live question at the start (it finishes while you talk).

---

## 1. The problem (30 s)

Organizations lose knowledge: a fix from last year sits in a PDF, a decision is reversed in a meeting nobody
wrote up, numbers live in spreadsheets. Echo ingests all of it into one memory you can question, and every
answer cites its source.

## 2. Ask a live question first (30 s)

**Ask**: "Which protocol and port does Beacon telemetry use?" Let it run in the background.

## 3. Sources: everything in one place (1 min)

**Sources** shows the Northwind Robotics sample: a PDF incident report, a PowerPoint roadmap, a Word spec, an
Excel budget, a scanned whiteboard photo (OCR), e-mails and an `.mbox`, a meeting recording (Whisper
transcription) and **real Gmail messages** imported over OAuth (read-only).

Point out: every source is stored in PostgreSQL, split into passages and searchable.

## 4. Knowledge: what Echo extracted (1 min)

**Knowledge** lists decisions, issues, risks, facts and action items, each linked to the passage it came from.
Show the decisions and action items. (The VoltCell -> Ampere reversal is best shown through the Ask answer.)

## 5. Discoveries: forgotten knowledge (1 min)

**Discoveries** links new problems to old solutions: the Beacon drones' Wi-Fi drops (March 2026 e-mail) match
the Atlas robots' Wi-Fi incident fixed in June 2025. Nobody on Beacon knew about it.

## 6. Ask: answers with citations (2 min)

Open the saved answers:

| Question | What it shows |
|---|---|
| What was the root cause of the Atlas Wi-Fi disconnects, and how was it fixed? | Answer from a PDF, cited |
| Have we seen Wi-Fi disconnect problems like Beacon's before? How were they fixed? | Forgotten solution |
| Which budget lines were over plan in Q1 2026? | Numbers from the Excel sheet, cited (use the newest answer). The full answer is Beacon Hardware +EUR 16,500 **and Atlas Network +EUR 11,250**; the small local model may list only the first |
| Why did we change the Beacon battery supplier, and who decided? | Reversed decision VoltCell -> Ampere, from the meeting recording and roadmap |

Best moment: the Wi-Fi history answer. It connects a new problem to a fix from a year earlier that the
new team did not know about, and cites both sources.

Be honest about the engine: it is a 2-billion-parameter model on a laptop CPU, so answers take minutes and can
miss details. The same app with the Gemini engine (one switch in Settings) is faster and more complete.

Click a citation to open the exact passage. Then show the live answer from step 2.

## 7. Privacy, engines and security (1 min)

- **Settings**: the engine is **Haystack + Ollama, running locally**, so no data leaves the machine and there is
  no API cost. Gemini is available only if a user switches to it.
- Password sign-in, account lockout after 5 wrong passwords, sign-out revokes the session, idle logout after
  30 minutes, no self-registration on the public deployment.
- The agent's SQL runs in a read-only sandbox that can only see the signed-in user's data.

## If something goes wrong

- **"Backend unreachable"** in Streamlit: check the laptop is online and the tunnel is still running. If the
  tunnel was restarted it has a new address: update `ECHO_API_URL` in the Streamlit app's Secrets and reboot it.
- **An answer is slow:** show a saved answer instead; the local model runs on the laptop's CPU.
- **Signed out:** sessions end after 30 minutes idle; sign in again.
