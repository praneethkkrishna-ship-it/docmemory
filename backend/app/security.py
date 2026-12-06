"""Security helpers: password policy, login throttling, HTTP security headers.

* Password policy (new passwords only): at least 10 characters, letters plus a digit or symbol,
  not a well-known password, and not containing the email name.
* Login throttling, two layers:
    - per account (in the database, so it holds across instances/restarts): after
      LOGIN_MAX_FAILURES wrong passwords the account is locked for LOGIN_LOCK_MINUTES;
    - per client IP (in memory, per instance): at most LOGIN_MAX_FAILURES_PER_IP failures per
      LOGIN_LOCK_MINUTES window, which slows password spraying across many accounts.
  Both answer 429 with the same generic message.
* Security headers on every response: CSP (scripts/styles/connections only from this origin),
  no framing by other sites, no MIME sniffing, no referrer, HSTS on HTTPS.
"""
from __future__ import annotations

import re
import threading
import time
from collections import defaultdict, deque

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from .config import get_settings

COMMON_PASSWORDS = set("""password password1 password123 passw0rd 123456789 1234567890 12345678910 qwerty123
qwertyuiop 1q2w3e4r5t iloveyou123 welcome123 admin12345 administrator letmein123 changeme123 football123
monkey12345 dragon12345 sunshine123 princess123 trustno1234 abc1234567 abcdef1234 baseball123 superman123
starwars123 echo123456 northwind1 0987654321 1111111111 aaaaaaaaaa""".split())

LOCKED_MESSAGE = "Too many failed sign-in attempts. Wait a few minutes and try again."


def password_problem(password: str, email: str = "") -> str | None:
    """Returns why a new password is not acceptable, or None."""
    if len(password) < 10:
        return "Password must be at least 10 characters."
    if len(password) > 128:
        return "Password must be at most 128 characters."
    if not re.search(r"[A-Za-z]", password) or not re.search(r"[^A-Za-z]", password):
        return "Password must contain letters and at least one digit or symbol."
    if password.lower() in COMMON_PASSWORDS or len(set(password)) < 4:
        return "This password is too common or too simple."
    name = email.split("@")[0].lower()
    if len(name) >= 4 and name in password.lower():
        return "Password must not contain your email name."
    return None


class IpThrottle:
    """Sliding-window failure counter per client IP (in memory)."""

    def __init__(self):
        self._fails: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _window(self) -> float:
        return get_settings().login_lock_minutes * 60

    def _prune(self, q: deque, now: float) -> None:
        while q and q[0] < now - self._window():
            q.popleft()

    def blocked(self, ip: str) -> bool:
        now = time.time()
        with self._lock:
            q = self._fails[ip]
            self._prune(q, now)
            return len(q) >= get_settings().login_max_failures_per_ip

    def fail(self, ip: str) -> None:
        with self._lock:
            self._fails[ip].append(time.time())

    def reset(self) -> None:  # tests
        with self._lock:
            self._fails.clear()


ip_throttle = IpThrottle()


class SignupLimit:
    """Caps new accounts per hour across the whole server. Per-IP limits do not help here: every
    Streamlit user reaches the backend from the same Streamlit Cloud address."""

    def __init__(self):
        self._times: deque = deque()
        self._lock = threading.Lock()

    def take(self) -> bool:
        now = time.time()
        with self._lock:
            while self._times and self._times[0] < now - 3600:
                self._times.popleft()
            if len(self._times) >= get_settings().max_signups_per_hour:
                return False
            self._times.append(now)
            return True

    def reset(self) -> None:  # tests
        with self._lock:
            self._times.clear()


signup_limit = SignupLimit()
SIGNUP_BUSY = "Too many new accounts right now. Try again in an hour."


def client_ip(request: Request) -> str:
    # uvicorn --proxy-headers rewrites request.client from X-Forwarded-For for trusted proxies only
    return request.client.host if request.client else "unknown"


CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "media-src 'self' blob:; connect-src 'self'; frame-src 'self' blob:; object-src 'none'; base-uri 'self'; "
       "form-action 'self'; frame-ancestors 'self'")


class SecurityHeaders(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        h = response.headers
        h.setdefault("Content-Security-Policy", CSP)
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "SAMEORIGIN")
        h.setdefault("Referrer-Policy", "no-referrer")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if request.url.path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")  # API answers contain private data
        if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response
