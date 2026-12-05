"""Logging policy: log IDs, counts, timings and error *types* - never document
content, search queries, filenames or credentials.

A redaction filter is a second line of defence: it masks anything that looks
like an API key, bearer token or connection-string password if one slips into
a message (e.g. inside a third-party exception string).
"""
from __future__ import annotations

import logging
import re

_PATTERNS = [
    (re.compile(r"AIza[0-9A-Za-z_\-]{20,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(api[_-]?key|x-goog-api-key|token|secret|password)(\s*[=:]\s*)\S+"), r"\1\2[REDACTED]"),
    (re.compile(r"(://[^:/\s]+:)[^@\s]+@"), r"\1[REDACTED]@"),
    (re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+"), "[REDACTED_JWT]"),
]


def redact(text: str) -> str:
    for pat, repl in _PATTERNS:
        text = pat.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        record.msg = redact(msg)
        record.args = None
        if record.exc_info:
            # Keep exception type, drop potentially content-bearing traceback text.
            etype = record.exc_info[0].__name__ if record.exc_info[0] else "Exception"
            record.msg = f"{record.msg} [{etype}]"
            record.exc_info = None
            record.exc_text = None
        return True


def safe_error(exc: BaseException, limit: int = 300) -> str:
    """Short, redacted error string suitable for storing/showing to the owner."""
    return redact(f"{type(exc).__name__}: {exc}")[:limit]


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(level.upper())
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    handler.addFilter(RedactingFilter())
    root.handlers = [handler]
    # uvicorn's access log prints full URLs; we log our own sanitized line instead.
    logging.getLogger("uvicorn.access").disabled = True
    # third-party HTTP clients can log request details at DEBUG
    for noisy in ("httpx", "httpcore", "google_genai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
