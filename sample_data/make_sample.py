"""Generate the Northwind Robotics demo dataset (fictional company, fictional people).

Usage:  python sample_data/make_sample.py            -> writes sample_data/northwind/
        (Windows: also renders the meeting recording with the built-in speech synthesizer)

The dataset is designed to exercise every Echo feature:
  * Forgotten-knowledge discovery: the 2026 Beacon email describes robots dropping Wi-Fi when moving
    between access points - the same problem the Atlas team solved in mid-2025 (incident report PDF).
  * Memory evolution / conflict: the January roadmap deck records the decision to use VoltCell
    batteries; the March meeting recording reverses it (switch to Ampere Energy).
  * Structured questions: budget spreadsheet (planned vs actual per project/quarter).
  * Technical document (DOCX spec), handwritten-style whiteboard photo (OCR + Gemini),
    a mailbox export with weekly updates and action items.
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
from email.message import EmailMessage
from email.utils import format_datetime
from datetime import datetime, timezone
from pathlib import Path

OUT = Path(__file__).resolve().parent / "northwind"


def pdf_incident_report():
    from fpdf import FPDF

    pdf = FPDF()
    pdf.set_auto_page_break(True, 18)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, "Northwind Robotics - Incident Report INC-2025-041", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 11)
    body = [
        ("Project", "Atlas (autonomous warehouse picking robots), Rotterdam site"),
        ("Date", "12 June 2025"),
        ("Author", "Lena Fischer, Network Engineering Lead"),
        ("Summary", "Between 2 and 9 June 2025, Atlas robots lost their Wi-Fi connection for 4-12 seconds "
                    "while driving between aisles. Each drop paused the robot's task and caused 37 delayed "
                    "orders. The robots kept a weak connection to the old access point instead of roaming "
                    "to the closer one (the 'sticky client' problem)."),
        ("Root cause", "The robot Wi-Fi modules (Quectel FC41D, firmware 4.1.7) only roam when the signal "
                       "drops below -85 dBm, and the access points did not support fast BSS transition, so "
                       "every roam required a full WPA2-Enterprise re-authentication (about 3 seconds)."),
        ("Fix", "1) Enabled 802.11r fast BSS transition and 802.11k neighbour reports on all access points. "
                "2) Upgraded robot module firmware to 4.2.1 and set the roaming threshold to -70 dBm. "
                "3) Reduced access point transmit power from 23 dBm to 17 dBm so cells overlap less. "
                "After the change, roam time fell to under 50 ms and no disconnects were seen in 3 weeks."),
        ("Lesson learned", "Any new site with moving robots must have 802.11r/k enabled and a robot roaming "
                           "threshold around -70 dBm before go-live. Add this to the site commissioning checklist."),
        ("Owner of follow-up", "Lena Fischer - update the commissioning checklist by 30 June 2025."),
    ]
    for head, text in body:
        pdf.set_font("Helvetica", "B", 11)
        pdf.cell(0, 8, head, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 11)
        pdf.multi_cell(0, 6, text, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)
    pdf.output(str(OUT / "atlas_incident_report_INC-2025-041.pdf"))


def pptx_roadmap():
    from pptx import Presentation
    from pptx.util import Inches, Pt

    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[0])
    s.shapes.title.text = "Beacon Program - 2026 Roadmap"
    s.placeholders[1].text = "Northwind Robotics product review, 15 January 2026 - presented by Arjun Mehta"

    def bullets(title, lines, notes=None):
        sl = prs.slides.add_slide(prs.slide_layouts[1])
        sl.shapes.title.text = title
        tf = sl.placeholders[1].text_frame
        tf.text = lines[0]
        for ln in lines[1:]:
            tf.add_paragraph().text = ln
        if notes:
            sl.notes_slide.notes_text_frame.text = notes

    bullets("Beacon: what it is", ["Indoor inventory-scanning drone for warehouses",
                                   "Pilot customer: Halden Logistics, Oslo warehouse (go-live May 2026)",
                                   "Fleet of 12 drones, docking stations every 40 m"])
    bullets("Decision: battery supplier", [
        "Decision (15 Jan 2026): VoltCell is the battery cell supplier for Beacon",
        "Reason: lowest unit price (EUR 41 per pack vs EUR 49 for Ampere Energy)",
        "Risk: VoltCell has not shipped this cell format at volume before",
        "Decided by: Arjun Mehta (Program Lead) with Sofia Rossi (Procurement)"],
        notes="Sofia flagged that VoltCell's sample lead time slipped twice in 2025. We accepted the risk "
              "because of the price difference. Review if first delivery slips past March.")
    bullets("Milestones", ["Feb 2026: navigation software v2", "Mar 2026: battery qualification",
                           "Apr 2026: on-site network survey at Oslo", "May 2026: pilot go-live"])
    sl = prs.slides.add_slide(prs.slide_layouts[5])
    sl.shapes.title.text = "Budget by quarter (EUR k)"
    rows = [("Quarter", "Planned", "Owner"), ("Q1", "420", "Arjun Mehta"), ("Q2", "510", "Arjun Mehta")]
    tbl = sl.shapes.add_table(3, 3, Inches(1), Inches(2), Inches(6), Inches(1.5)).table
    for r, row in enumerate(rows):
        for c, v in enumerate(row):
            tbl.cell(r, c).text = v
            tbl.cell(r, c).text_frame.paragraphs[0].runs[0].font.size = Pt(16)
    # set the document dates (the library's template otherwise carries its own 2013 dates)
    prs.core_properties.created = prs.core_properties.modified = datetime(2026, 1, 15, 9, 0)
    prs.save(str(OUT / "beacon_roadmap_2026.pptx"))


def xlsx_budget():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Budget 2026"
    ws.append(["Project", "Quarter", "Category", "Planned EUR", "Actual EUR", "Owner"])
    data = [
        ("Beacon", "Q1", "Hardware", 180000, 196500, "Arjun Mehta"),
        ("Beacon", "Q1", "Software", 140000, 131200, "Mei Tanaka"),
        ("Beacon", "Q1", "Batteries", 100000, 64000, "Sofia Rossi"),
        ("Beacon", "Q2", "Hardware", 210000, None, "Arjun Mehta"),
        ("Beacon", "Q2", "Software", 150000, None, "Mei Tanaka"),
        ("Beacon", "Q2", "Batteries", 150000, None, "Sofia Rossi"),
        ("Atlas", "Q1", "Maintenance", 90000, 88400, "Lena Fischer"),
        ("Atlas", "Q1", "Network", 30000, 41250, "Lena Fischer"),
        ("Atlas", "Q2", "Maintenance", 90000, None, "Lena Fischer"),
        ("Atlas", "Q2", "Network", 20000, None, "Lena Fischer"),
    ]
    for r in data:
        ws.append(r)
    ws2 = wb.create_sheet("Headcount")
    ws2.append(["Team", "Engineers", "Lead"])
    for r in [("Beacon software", 7, "Mei Tanaka"), ("Beacon hardware", 5, "Arjun Mehta"),
              ("Network engineering", 3, "Lena Fischer"), ("Procurement", 2, "Sofia Rossi")]:
        ws2.append(r)
    wb.properties.created = datetime(2026, 4, 3, 10, 0)  # after Q1 actuals were booked
    path = OUT / "project_budget_2026.xlsx"
    wb.save(str(path))
    _set_xlsx_modified(path, "2026-04-03T10:00:00Z")


def _set_xlsx_modified(path: Path, iso: str) -> None:
    """openpyxl always stamps 'modified' with the current time on save; rewrite it in docProps/core.xml."""
    import re
    import zipfile

    with zipfile.ZipFile(path) as z:
        items = [(i, z.read(i.filename)) for i in z.infolist()]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for info, data in items:
            if info.filename == "docProps/core.xml":
                data = re.sub(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)",
                              rb"\g<1>" + iso.encode() + rb"\g<2>", data)
            z.writestr(info, data)


def docx_spec():
    from docx import Document

    d = Document()
    d.add_heading("Beacon Telemetry Protocol - Technical Specification v1.3", 0)
    d.add_paragraph("Owner: Mei Tanaka (Software Lead). Last updated 20 February 2026.")
    d.add_heading("1. Transport", 1)
    d.add_paragraph("Drones send telemetry over MQTT 5 with TLS 1.3 to the site gateway on port 8883. "
                    "QoS 1 is used for position and battery messages; QoS 0 for camera health. Messages are "
                    "batched every 200 ms. If the broker is unreachable for more than 5 seconds the drone "
                    "returns to the nearest dock.")
    d.add_heading("2. Message types", 1)
    t = d.add_table(rows=1, cols=3)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text, t.rows[0].cells[2].text = "Topic", "Rate", "Fields"
    for row in [("beacon/{id}/pose", "5 Hz", "x, y, z, yaw, covariance"),
                ("beacon/{id}/battery", "1 Hz", "voltage, current, temperature, state_of_charge"),
                ("beacon/{id}/scan", "on event", "barcode, shelf_id, confidence")]:
        cells = t.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = v
    d.add_heading("3. Network requirements", 1)
    d.add_paragraph("Drones move between aisles at up to 2 m/s and must hand over between Wi-Fi access points "
                    "without losing the MQTT session. Maximum tolerated interruption: 1 second. The network "
                    "design for each site is owned by the customer's IT team.")
    d.add_heading("4. Open questions", 1)
    d.add_paragraph("How should drones behave when the access point handover takes longer than 1 second? "
                    "Current behaviour is to hover and wait, which drains the battery.")
    d.core_properties.created = d.core_properties.modified = datetime(2026, 2, 20, 14, 0)
    d.save(str(OUT / "beacon_telemetry_spec_v1.3.docx"))


def whiteboard_png():
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1400, 900), (250, 250, 246))
    dr = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/Inkfree.ttf", 46)
        big = ImageFont.truetype("C:/Windows/Fonts/Inkfree.ttf", 60)
    except OSError:
        font = big = ImageFont.load_default()
    lines = ["Beacon standup - 5 Mar 2026", "", "- Oslo network survey moved to 14 April",
             "- Drones hover + drain battery when wifi drops", "  (seen 6x in test hall!)",
             "- Mei: add reconnect backoff to MQTT client", "- Sofia: chase VoltCell - samples late AGAIN",
             "- Risk: battery qualification slips"]
    y = 60
    for i, ln in enumerate(lines):
        dr.text((70, y), ln, fill=(20, 40, 120) if i else (160, 20, 20), font=big if i == 0 else font)
        y += 95 if i == 0 else 80
    img.save(OUT / "beacon_whiteboard_2026-03-05.png")


def _email(frm, to, subject, when, body, cc=None) -> EmailMessage:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = frm, to, subject
    if cc:
        m["Cc"] = cc
    m["Date"] = format_datetime(when)
    m["Message-ID"] = f"<{hashlib.sha1((subject + when.isoformat()).encode()).hexdigest()[:16]}@northwind.example>"
    m.set_content(body)
    return m


def eml_beacon_issue():
    m = _email("Mei Tanaka <mei.tanaka@northwind.example>", "Beacon Team <beacon@northwind.example>",
               "Beacon test hall: drones lose connection between access points",
               datetime(2026, 3, 2, 9, 40, tzinfo=timezone.utc),
               "Hi all,\n\nIn last week's test-hall runs the Beacon drones repeatedly lost their Wi-Fi "
               "connection for several seconds when flying from one aisle to the next. Logs show the drone "
               "stays attached to the access point it started on until the signal is very weak, then does a "
               "full re-authentication. During the gap the MQTT session drops and the drone hovers, which "
               "costs battery.\n\nWe have not found the cause yet. The Oslo customer network will have the "
               "same layout, so we need a fix before the May go-live.\n\nIdeas welcome - has anyone seen this "
               "before?\n\nMei\nSoftware Lead, Beacon")
    (OUT / "beacon_wifi_issue_2026-03-02.eml").write_bytes(bytes(m))


def mbox_updates():
    msgs = [
        _email("Arjun Mehta <arjun.mehta@northwind.example>", "Leadership <leads@northwind.example>",
               "Beacon weekly update - week 7", datetime(2026, 2, 13, 16, 0, tzinfo=timezone.utc),
               "Status: green.\n- Navigation software v2 merged (Mei's team).\n- VoltCell confirmed first "
               "sample delivery for 20 February.\n- Action: Sofia to send VoltCell the final cell drawing by "
               "16 Feb.\n\nArjun"),
        _email("Sofia Rossi <sofia.rossi@northwind.example>", "Arjun Mehta <arjun.mehta@northwind.example>",
               "VoltCell samples delayed again", datetime(2026, 2, 24, 11, 5, tzinfo=timezone.utc),
               "Arjun,\n\nVoltCell just told me the samples will not ship on 20 Feb; their new date is 'mid "
               "April'. That would push battery qualification past the May go-live. Ampere Energy can ship "
               "qualified packs in 3 weeks at EUR 49 per pack. I recommend we discuss switching at the "
               "supplier review on 10 March.\n\nSofia", cc="Mei Tanaka <mei.tanaka@northwind.example>"),
        _email("Arjun Mehta <arjun.mehta@northwind.example>", "Leadership <leads@northwind.example>",
               "Beacon weekly update - week 10", datetime(2026, 3, 6, 16, 30, tzinfo=timezone.utc),
               "Status: amber.\n- Battery supply at risk (VoltCell delay). Supplier review on 10 March.\n"
               "- Wi-Fi drop-outs in the test hall still unresolved (see Mei's mail).\n- Action: Mei to add "
               "MQTT reconnect backoff by 13 March.\n- Oslo network survey moved to 14 April.\n\nArjun"),
    ]
    with open(OUT / "beacon_updates.mbox", "wb") as f:
        for m in msgs:
            f.write(b"From MAILER-DAEMON Thu Jan  1 00:00:00 2026\n")
            f.write(bytes(m).replace(b"\nFrom ", b"\n>From ") + b"\n")


MEETING = [
    "Supplier review meeting for the Beacon program, tenth of March twenty twenty six.",
    "This is Arjun Mehta, program lead. With me are Sofia Rossi from procurement and Mei Tanaka from software.",
    "Sofia, please start with the battery situation.",
    "Thanks Arjun. VoltCell has now missed two sample dates. Their latest promise is mid April, which is after "
    "our qualification window. Ampere Energy can deliver qualified packs within three weeks. Ampere costs "
    "forty nine euros per pack instead of forty one, so about eight euros more per drone battery.",
    "Mei, any technical concern with Ampere?",
    "No. Ampere's cells have the same connector and a slightly higher capacity, so flight time improves by "
    "around six percent. Firmware needs only a new battery profile.",
    "Then the decision is: we switch the Beacon battery supplier from VoltCell to Ampere Energy, effective "
    "today. The reason is schedule risk. We cannot miss the Oslo go-live in May, and the extra cost is "
    "covered by the battery budget underspend in Q1.",
    "Action items. Sofia will sign the Ampere purchase order by thirteenth of March. "
    "Mei will add the Ampere battery profile to the firmware by twentieth of March. "
    "I will inform Halden Logistics about the change this week.",
    "One more topic. Mei, the Wi-Fi drop-outs in the test hall. Any progress?",
    "Not yet. We think the drones stick to the first access point too long. We will ask the network team "
    "for help.",
    "Okay. That's all, thank you everyone.",
]


def wav_meeting():
    if sys.platform != "win32":
        print("skip meeting recording (needs Windows speech synthesizer)")
        return
    text = " ".join(MEETING).replace("'", "''")
    out = str(OUT / "beacon_supplier_review_2026-03-10.wav").replace("'", "''")
    ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          f"$s.Rate = 0; $s.SetOutputToWaveFile('{out}'); $s.Speak('{text}'); $s.Dispose()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for f in (pdf_incident_report, pptx_roadmap, xlsx_budget, docx_spec, whiteboard_png, eml_beacon_issue,
              mbox_updates, wav_meeting):
        f()
        print("ok", f.__name__)
    (OUT.parent / "meeting_transcript_ground_truth.txt").write_text("\n".join(MEETING), encoding="utf-8")


if __name__ == "__main__":
    main()
