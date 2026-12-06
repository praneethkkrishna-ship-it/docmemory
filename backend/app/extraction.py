"""Upload validation and text extraction for every source kind.

kind         detection                         extraction
pdf          %PDF magic                        embedded text (pypdfium2); scanned pages -> Tesseract
image        PNG/JPEG magic                    Tesseract OCR (+ Gemini correction later)
pptx/docx    ZIP containing ppt/ or word/      python-pptx (slides + speaker notes) / python-docx
spreadsheet  ZIP with xl/ (xlsx) or .csv       openpyxl/csv -> datasets (queryable rows) + text preview
email        .eml (RFC 822 headers)            stdlib email: headers, body, attachments -> child sources
mailbox      .mbox                             split into one email source per message
text         .txt / .md                        UTF-8 text
audio/video  RIFF/ID3/ftyp/OggS/EBML magic     no local extraction; transcribed by Gemini (app.ai)

Why Tesseract for images: free, offline, Apache-2.0, gives word confidences. It is weak on
handwriting, so scanned pages are also sent (as images) to Gemini, which does the real reading.
"""
from __future__ import annotations

import csv
import email
import email.policy
import io
import mailbox
import os
import re
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Optional

from PIL import Image, ImageOps

from .config import get_settings

PDF_MAGIC = b"%PDF-"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
MAX_IMAGE_SIDE_FOR_AI = 2400
CHUNK_CHARS = 2500

MIME = {
    "pdf": "application/pdf",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv", "txt": "text/plain", "md": "text/markdown",
    "eml": "message/rfc822", "mbox": "application/mbox",
}


class UploadRejected(ValueError):
    """Raised for invalid uploads; message is safe to show the user."""


@dataclass
class ExtractedPage:
    page_number: int
    image_png: Optional[bytes]
    raw_text: str
    raw_source: str
    ocr_confidence: Optional[float]
    extraction_ms: int
    label: Optional[str] = None
    needs_ai: bool = False  # True for OCR'd/scanned pages -> Gemini correction step
    start_s: Optional[float] = None
    end_s: Optional[float] = None


@dataclass
class ExtractedSheet:
    sheet_name: str
    columns: list[dict]
    rows: list[dict]
    page_number: int  # the preview passage for this sheet


@dataclass
class ChildFile:
    filename: str
    data: bytes
    occurred_at: Optional[datetime] = None


@dataclass
class ExtractResult:
    pages: list[ExtractedPage] = field(default_factory=list)
    title: Optional[str] = None
    occurred_at: Optional[datetime] = None
    meta: dict = field(default_factory=dict)
    sheets: list[ExtractedSheet] = field(default_factory=list)
    children: list[ChildFile] = field(default_factory=list)
    external_id: Optional[str] = None


# ------------------------------------------------------------------ detection / validation
def _ext(filename: Optional[str]) -> str:
    return os.path.splitext(filename or "")[1].lower().lstrip(".")


# The only file types Echo accepts. The extension must be on this list AND the content must match it.
ALLOWED_TYPES: dict[str, tuple[str, ...]] = {
    "pdf": ("application/pdf",), "png": ("image/png",), "jpg": ("image/jpeg",), "jpeg": ("image/jpeg",),
    "pptx": (MIME["pptx"],), "docx": (MIME["docx"],), "xlsx": (MIME["xlsx"],),
    "csv": (MIME["csv"],), "txt": (MIME["txt"],), "md": (MIME["md"],),
    "eml": (MIME["eml"],), "mbox": (MIME["mbox"],),
    "mp3": ("audio/mpeg",), "wav": ("audio/wav",), "m4a": ("audio/mp4", "video/mp4"), "flac": ("audio/flac",),
    "ogg": ("audio/ogg",), "mp4": ("video/mp4", "audio/mp4"), "webm": ("video/webm",),
}
SUPPORTED_TEXT = "PDF, PNG, JPG, PPTX, DOCX, XLSX, CSV, TXT, MD, EML, MBOX, MP3, WAV, M4A, FLAC, OGG, MP4, WEBM"


def sniff(data: bytes, filename: Optional[str] = None) -> Optional[tuple[str, str]]:
    """Return (kind, mime), or None if the type is not supported. With a filename, the extension must be in
    ALLOWED_TYPES and match the detected content (a renamed file is rejected)."""
    r = _sniff_content(data, filename)
    if r is None or filename is None:
        return r
    allowed = ALLOWED_TYPES.get(_ext(filename))
    if not allowed or r[1] not in allowed:
        return None
    if _ext(filename) == "m4a":  # some .m4a files carry a generic MP4 brand
        return "audio", "audio/mp4"
    return r


def _sniff_content(data: bytes, filename: Optional[str] = None) -> Optional[tuple[str, str]]:
    """(kind, mime) from content (plus extension only for plain-text formats)."""
    if data.startswith(PDF_MAGIC):
        return "pdf", MIME["pdf"]
    if data.startswith(PNG_MAGIC):
        return "image", "image/png"
    if data.startswith(JPEG_MAGIC):
        return "image", "image/jpeg"
    if data.startswith(b"PK\x03\x04"):
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        except zipfile.BadZipFile:
            return None
        if any(n.startswith("ppt/") for n in names):
            return "pptx", MIME["pptx"]
        if any(n.startswith("word/") for n in names):
            return "docx", MIME["docx"]
        if any(n.startswith("xl/") for n in names):
            return "spreadsheet", MIME["xlsx"]
        return None
    # audio / video containers
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio", "audio/wav"
    if data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio", "audio/mpeg"
    if data[:4] == b"fLaC":
        return "audio", "audio/flac"
    if data[:4] == b"OggS":
        return "audio", "audio/ogg"
    if data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in (b"M4A ", b"M4B "):
            return "audio", "audio/mp4"
        return "video", "video/mp4"
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return "video", "video/webm"
    # text-based formats: decide by extension, then sanity-check content
    ext = _ext(filename)
    if ext == "eml":
        # Real e-mails (e.g. from Gmail) can carry many KB of Received / ARC / DKIM headers before From:,
        # so look at the whole header block (up to the first blank line), not just the first 4 KB.
        head = data[:262144].decode("latin-1")
        if "\x00" in head:
            return None
        block = re.split(r"\r?\n\r?\n", head, maxsplit=1)[0]
        return ("email", MIME["eml"]) if re.search(r"(?im)^(from|subject|date|message-id):", block) else None
    if ext in ("mbox", "csv", "txt", "md"):
        try:
            head = data[:4096].decode("utf-8")
        except UnicodeDecodeError:
            try:
                head = data[:4096].decode("latin-1")
            except Exception:
                return None
        if "\x00" in head:
            return None
        if ext == "mbox":
            return ("mailbox", MIME["mbox"]) if head.startswith("From ") else None
        if ext == "csv":
            return "spreadsheet", MIME["csv"]
        return "text", MIME[ext]
    return None


def sniff_mime(data: bytes) -> Optional[str]:  # backwards-compatible helper (eval script)
    r = sniff(data)
    return r[1] if r else None


def validate_upload(data: bytes, filename: Optional[str]) -> tuple[str, str]:
    """Return (kind, mime) or raise UploadRejected."""
    s = get_settings()
    if not data:
        raise UploadRejected("Empty file.")
    ext = _ext(filename)
    if ext not in ALLOWED_TYPES:
        raise UploadRejected(f"{'.' + ext if ext else 'Files without an extension'} "
                             f"{'files are' if ext else 'are'} not supported. Supported: {SUPPORTED_TEXT}.")
    r = sniff(data, filename)
    if r is None:
        raise UploadRejected(f"This file is not a valid .{ext} file (its content does not match the extension).")
    kind, mime = r
    limit = s.max_media_bytes if kind in ("audio", "video", "mailbox") else s.max_upload_bytes
    if len(data) > limit:
        raise UploadRejected(f"File exceeds {limit // (1024 * 1024)} MB limit for {kind} files.")
    if kind == "pdf":
        import pypdfium2 as pdfium
        try:
            pdf = pdfium.PdfDocument(data)
        except pdfium.PdfiumError:
            raise UploadRejected("PDF is corrupt, encrypted or password-protected.")
        try:
            n = len(pdf)
        finally:
            pdf.close()
        if n == 0:
            raise UploadRejected("PDF has no pages.")
        if n > s.max_pages_per_document:
            raise UploadRejected(f"PDF has {n} pages; the limit is {s.max_pages_per_document}.")
    elif kind == "image":
        _open_image(data)
    elif kind in ("pptx", "docx", "spreadsheet") and mime != MIME["csv"]:
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
            total = sum(i.file_size for i in zf.infolist())
        except zipfile.BadZipFile:
            raise UploadRejected("Office file is corrupt.")
        if total > 20 * limit:  # zip bomb guard
            raise UploadRejected("Office file expands to an unreasonable size.")
    return kind, mime


# ------------------------------------------------------------------ images / OCR
def _open_image(data: bytes) -> Image.Image:
    s = get_settings()
    Image.MAX_IMAGE_PIXELS = s.max_image_pixels
    try:
        img = Image.open(io.BytesIO(data))
        img.verify()
        img = Image.open(io.BytesIO(data))
        img.load()
    except Image.DecompressionBombError:
        raise UploadRejected("Image resolution is too large.")
    except Exception:
        raise UploadRejected("Image file is corrupt or unreadable.")
    if img.width * img.height > s.max_image_pixels:
        raise UploadRejected("Image resolution is too large.")
    return ImageOps.exif_transpose(img).convert("RGB")


def _to_png(img: Image.Image) -> bytes:
    if max(img.size) > MAX_IMAGE_SIDE_FOR_AI:
        img = img.copy()
        img.thumbnail((MAX_IMAGE_SIDE_FOR_AI, MAX_IMAGE_SIDE_FOR_AI))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def tesseract_available() -> bool:
    s = get_settings()
    if s.ocr_engine != "tesseract":
        return False
    try:
        import pytesseract
        if s.tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = s.tesseract_cmd
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def ocr_image(img: Image.Image) -> tuple[str, Optional[float]]:
    import pytesseract

    s = get_settings()
    if s.tesseract_cmd:
        pytesseract.pytesseract.tesseract_cmd = s.tesseract_cmd
    data = pytesseract.image_to_data(ImageOps.grayscale(img), lang=s.tesseract_lang,
                                     output_type=pytesseract.Output.DICT)
    lines: dict[tuple, list[str]] = {}
    confs: list[float] = []
    for i, word in enumerate(data["text"]):
        if not word or not word.strip():
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(word)
        try:
            c = float(data["conf"][i])
            if c >= 0:
                confs.append(c)
        except (TypeError, ValueError):
            pass
    out, prev = [], None
    for key in sorted(lines):
        if prev is not None and key[:2] != prev:
            out.append("")
        out.append(" ".join(lines[key]))
        prev = key[:2]
    return "\n".join(out).strip(), (round(sum(confs) / len(confs), 1) if confs else None)


def _ocr_or_unavailable(img: Image.Image) -> tuple[str, str, Optional[float]]:
    if tesseract_available():
        text, conf = ocr_image(img)
        return text, "ocr", conf
    return "", "ocr_unavailable", None


# ------------------------------------------------------------------ helpers
def chunk_text(text: str, size: int = CHUNK_CHARS) -> list[str]:
    """Split on paragraph boundaries into ~size-character chunks."""
    paras = [p for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        while len(p) > size:  # very long paragraph
            head, p = p[:size], p[size:]
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(head)
        if cur and len(cur) + len(p) + 2 > size:
            chunks.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    return chunks or ([text.strip()] if text.strip() else [])


def _text_pages(text: str, source: str, label_prefix: str = "Part") -> list[ExtractedPage]:
    chunks = chunk_text(text)
    return [ExtractedPage(i + 1, None, c, source, None, 0, label=f"{label_prefix} {i + 1}" if len(chunks) > 1 else None)
            for i, c in enumerate(chunks)]


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3", "table"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1

    def handle_data(self, d):
        if not self._skip:
            self.parts.append(d)


def html_to_text(html: str) -> str:
    p = _HTMLText()
    p.feed(html)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", "".join(p.parts))).strip()


def _jsonable(v):
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == datetime.min.time() else v.isoformat(timespec="minutes")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, (int, float, str, bool)) or v is None:
        return v
    return str(v)


def _number(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    if isinstance(v, str):
        t = v.strip().replace(",", "").replace("$", "").replace("€", "").replace("£", "")
        if re.fullmatch(r"-?\d+(\.\d+)?", t):
            return float(t) if "." in t else int(t)
    return None


def _sheet_from_rows(name: str, rows: list[list], page_number: int, max_rows: int) -> Optional[tuple[ExtractedSheet, str]]:
    rows = [r for r in rows if any(c not in (None, "") for c in r)]
    if not rows:
        return None
    header_idx = next((i for i, r in enumerate(rows[:10]) if sum(c not in (None, "") for c in r) >= 2), 0)
    header = rows[header_idx]
    names, seen = [], set()
    for i, h in enumerate(header):
        n = str(h).strip() if h not in (None, "") else f"column_{i + 1}"
        base, k = n, 2
        while n.lower() in seen:
            n, k = f"{base}_{k}", k + 1
        seen.add(n.lower())
        names.append(n)
    records = []
    for r in rows[header_idx + 1: header_idx + 1 + max_rows]:
        rec = {}
        for i, n in enumerate(names):
            v = r[i] if i < len(r) else None
            num = _number(v)
            rec[n] = num if num is not None else _jsonable(v)
        records.append(rec)
    cols = []
    for n in names:
        vals = [rec[n] for rec in records if rec[n] not in (None, "")]
        if vals and all(isinstance(v, (int, float)) for v in vals):
            t = "number"
        elif vals and all(isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}.*", v) for v in vals):
            t = "date"
        else:
            t = "text"
        cols.append({"name": n, "type": t})
    preview_rows = records[:40]
    lines = [f"Sheet: {name}", f"Columns: {', '.join(f'{c['name']} ({c['type']})' for c in cols)}",
             f"Rows: {len(records)}", "", " | ".join(names)]
    lines += [" | ".join("" if rec[n] is None else str(rec[n]) for n in names) for rec in preview_rows]
    if len(records) > len(preview_rows):
        lines.append(f"... {len(records) - len(preview_rows)} more rows (query the dataset for all rows)")
    return ExtractedSheet(name, cols, records, page_number), "\n".join(lines)


def _parse_date(v) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    return None


# ------------------------------------------------------------------ extractors
def _extract_pdf(data: bytes) -> ExtractResult:
    import pypdfium2 as pdfium

    s = get_settings()
    res = ExtractResult()
    pdf = pdfium.PdfDocument(data)
    try:
        meta = pdf.get_metadata_dict() if hasattr(pdf, "get_metadata_dict") else {}
        if meta.get("Title"):
            res.title = meta["Title"][:500]
        for idx in range(min(len(pdf), s.max_pages_per_document)):
            t0 = time.perf_counter()
            page = pdf[idx]
            tp = page.get_textpage()
            embedded = (tp.get_text_bounded() or "").replace("\r\n", "\n").replace("\r", "\n").strip()
            tp.close()
            img = page.render(scale=s.pdf_render_dpi / 72).to_pil().convert("RGB")
            page.close()
            if len(embedded) >= s.min_embedded_chars_per_page:
                text, source, conf, needs_ai = embedded, "pdf_text", None, False
            else:
                text, source, conf = _ocr_or_unavailable(img)
                needs_ai = True
            res.pages.append(ExtractedPage(idx + 1, _to_png(img), text, source, conf,
                                           int((time.perf_counter() - t0) * 1000), label=f"Page {idx + 1}",
                                           needs_ai=needs_ai))
    finally:
        pdf.close()
    return res


def _extract_image(data: bytes) -> ExtractResult:
    t0 = time.perf_counter()
    img = _open_image(data)
    text, source, conf = _ocr_or_unavailable(img)
    return ExtractResult(pages=[ExtractedPage(1, _to_png(img), text, source, conf,
                                              int((time.perf_counter() - t0) * 1000), needs_ai=True)])


def _extract_pptx(data: bytes) -> ExtractResult:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    res = ExtractResult()
    cp = prs.core_properties
    res.title = (cp.title or None)
    res.occurred_at = _parse_date(cp.modified) or _parse_date(cp.created)
    for i, slide in enumerate(prs.slides, 1):
        parts, title = [], None
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                txt = shape.text_frame.text.strip()
                if title is None and getattr(shape, "is_placeholder", False) and \
                        "TITLE" in str(getattr(shape.placeholder_format, "type", "")):
                    title = txt.splitlines()[0]
                parts.append(txt)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    parts.append(" | ".join(c.text.strip() for c in row.cells))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                parts.append(f"Speaker notes: {notes}")
        title = title or (parts[0].splitlines()[0][:80] if parts else None)
        if res.title is None and title:
            res.title = title
        res.pages.append(ExtractedPage(i, None, "\n".join(parts), "pptx", None, 0,
                                       label=f"Slide {i}" + (f": {title[:80]}" if title else "")))
    return res


def _extract_docx(data: bytes) -> ExtractResult:
    import docx

    d = docx.Document(io.BytesIO(data))
    res = ExtractResult()
    cp = d.core_properties
    res.title = cp.title or None
    res.occurred_at = _parse_date(cp.modified) or _parse_date(cp.created)
    blocks: list[tuple[Optional[str], str]] = []  # (heading, text)
    heading = None
    body = d.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = docx.text.paragraph.Paragraph(child, d)
            t = p.text.strip()
            if not t:
                continue
            if p.style is not None and p.style.name.lower().startswith(("heading", "title")):
                heading = t[:150]
                if res.title is None:
                    res.title = heading
                blocks.append((heading, f"## {t}"))
            else:
                blocks.append((heading, t))
        elif tag == "tbl":
            tbl = docx.table.Table(child, d)
            rows = [" | ".join(c.text.strip() for c in r.cells) for r in tbl.rows]
            blocks.append((heading, "\n".join(rows)))
    # chunk, keeping the current heading as the passage label
    pages, cur, cur_head = [], "", None
    for head, t in blocks:
        if cur and (len(cur) + len(t) > CHUNK_CHARS or (t.startswith("## ") and len(cur) > 600)):
            pages.append((cur_head, cur))
            cur = ""
        if not cur:
            cur_head = head
        cur = f"{cur}\n\n{t}" if cur else t
    if cur:
        pages.append((cur_head, cur))
    res.pages = [ExtractedPage(i + 1, None, t, "docx", None, 0, label=h or f"Part {i + 1}")
                 for i, (h, t) in enumerate(pages)]
    return res


def _extract_spreadsheet(data: bytes, mime: str, filename: str) -> ExtractResult:
    s = get_settings()
    res = ExtractResult()
    sheets: list[tuple[str, list[list]]] = []
    if mime == MIME["csv"]:
        text = _decode(data)
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        sheets.append((os.path.splitext(filename)[0] or "data", list(csv.reader(io.StringIO(text), dialect))))
    else:
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            res.occurred_at = _parse_date(wb.properties.modified) or _parse_date(wb.properties.created)
            res.title = wb.properties.title or None
            for ws in wb.worksheets:
                rows = []
                for r in ws.iter_rows(values_only=True):
                    rows.append(list(r))
                    if len(rows) > s.max_sheet_rows + 10:
                        break
                sheets.append((ws.title, rows))
        finally:
            wb.close()
    for name, rows in sheets:
        out = _sheet_from_rows(name, rows, len(res.pages) + 1, s.max_sheet_rows)
        if out is None:
            continue
        sheet, preview = out
        res.sheets.append(sheet)
        res.pages.append(ExtractedPage(sheet.page_number, None, preview, "spreadsheet", None, 0, label=f"Sheet: {name}"))
    return res


def _addr(v) -> str:
    return ", ".join(f"{n} <{a}>" if n else a for n, a in getaddresses([str(v)]) if a) if v else ""


def parse_email(data: bytes) -> ExtractResult:
    msg = email.message_from_bytes(data, policy=email.policy.default)
    res = ExtractResult()
    subject = str(msg.get("Subject", "") or "").strip()
    res.title = subject or "(no subject)"
    try:
        res.occurred_at = parsedate_to_datetime(msg["Date"]) if msg.get("Date") else None
        if res.occurred_at and res.occurred_at.tzinfo is None:
            res.occurred_at = res.occurred_at.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        res.occurred_at = None
    res.meta = {"from": _addr(msg.get("From")), "to": _addr(msg.get("To")), "cc": _addr(msg.get("Cc")),
                "subject": subject, "message_id": str(msg.get("Message-ID", "") or "").strip() or None,
                "in_reply_to": str(msg.get("In-Reply-To", "") or "").strip() or None}
    res.external_id = res.meta["message_id"]
    body = ""
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is not None:
        content = part.get_content()
        body = html_to_text(content) if part.get_content_type() == "text/html" else content
    body = re.sub(r"\r\n?", "\n", body).strip()
    header = (f"From: {res.meta['from']}\nTo: {res.meta['to']}\n" + (f"Cc: {res.meta['cc']}\n" if res.meta["cc"] else "")
              + f"Date: {res.occurred_at.isoformat() if res.occurred_at else 'unknown'}\nSubject: {subject}\n\n")
    chunks = chunk_text(body) or [""]
    res.pages = [ExtractedPage(i + 1, None, (header if i == 0 else f"(continued) Subject: {subject}\n\n") + c, "email",
                               None, 0, label="Email" if len(chunks) == 1 else f"Email part {i + 1}")
                 for i, c in enumerate(chunks)]
    names = []
    for att in msg.iter_attachments():
        fname = att.get_filename() or "attachment"
        payload = att.get_payload(decode=True) or b""
        if payload and sniff(payload, fname):
            res.children.append(ChildFile(fname, payload, res.occurred_at))
        names.append(fname)
    if names:
        res.meta["attachments"] = names
    return res


def split_mbox(data: bytes, limit: int) -> list[bytes]:
    with tempfile.NamedTemporaryFile(delete=False, suffix=".mbox") as f:
        f.write(data)
        path = f.name
    try:
        box = mailbox.mbox(path, create=False)
        out = []
        for i, m in enumerate(box):
            if i >= limit:
                break
            out.append(m.as_bytes())
        box.close()
        return out
    finally:
        os.unlink(path)


def extract(data: bytes, kind: str, mime: str, filename: str = "") -> ExtractResult:
    """Run the local extractor for a source kind. Audio/video return no pages (Gemini transcribes)."""
    if kind == "pdf":
        return _extract_pdf(data)
    if kind == "image":
        return _extract_image(data)
    if kind == "pptx":
        return _extract_pptx(data)
    if kind == "docx":
        return _extract_docx(data)
    if kind == "spreadsheet":
        return _extract_spreadsheet(data, mime, filename)
    if kind == "email":
        return parse_email(data)
    if kind == "mailbox":
        s = get_settings()
        res = ExtractResult(title=filename)
        res.children = [ChildFile(f"message-{i + 1}.eml", m) for i, m in
                        enumerate(split_mbox(data, s.max_children_per_mailbox))]
        return res
    if kind == "text":
        return ExtractResult(pages=_text_pages(_decode(data), "text"))
    if kind in ("audio", "video"):
        return ExtractResult()
    raise UploadRejected(f"Unsupported kind {kind}")


def extract_pages(data: bytes, mime: str) -> list[ExtractedPage]:
    """Backwards-compatible: PDF/image page extraction (used by the OCR eval)."""
    return _extract_pdf(data).pages if mime == "application/pdf" else _extract_image(data).pages
