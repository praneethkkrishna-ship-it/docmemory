"""Durable job queue on the main database + APScheduler polling worker.

Guarantees
* Durable: jobs are rows; a restart (or Cloud Run instance swap) loses nothing.
* Exactly-one-claim: PostgreSQL `FOR UPDATE SKIP LOCKED` lets several workers poll safely.
* Idempotent: each job has a unique idempotency_key (enqueue twice = one job) and every
  handler checks current state before doing work, so a retried job never duplicates output.
* Timeouts: each handler runs with a wall-clock limit (JOB_TIMEOUT_S); jobs stuck in
  `running` (worker crashed) are reclaimed after the timeout + grace period.
* Retries: exponential backoff with jitter, capped, up to JOB_MAX_ATTEMPTS; errors marked
  non-retryable (bad input, missing config, budget exceeded) fail immediately.
"""
from __future__ import annotations

import logging
import random
import socket
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import get_settings
from .db import SessionLocal, get_engine
from .logging_config import safe_error
from .models import Job

log = logging.getLogger("docmemory.jobs")
WORKER_ID = f"{socket.gethostname()[:40]}-{uuid.uuid4().hex[:8]}"


class PermanentJobError(Exception):
    """Raise from a handler to fail the job without retrying."""


class RetryableJobError(Exception):
    pass


# ---- "Stop" for chat answers. The endpoint marks the message; the running answer checks before each model
# call (the call already in progress finishes first) and gives up without retrying.
import contextvars as _cv

current_message: _cv.ContextVar[Optional[str]] = _cv.ContextVar("current_message", default=None)
_stopped: set[str] = set()
_stopped_lock = threading.Lock()


def request_stop(message_id: str) -> None:
    with _stopped_lock:
        _stopped.add(message_id)


def is_stopped(message_id: Optional[str]) -> bool:
    with _stopped_lock:
        return bool(message_id) and message_id in _stopped


def check_stop() -> None:
    if is_stopped(current_message.get()):
        raise PermanentJobError("Stopped by you.")


Handler = Callable[[Session, Job], None]
FailureHook = Callable[[Session, Job, str], None]
HANDLERS: dict[str, Handler] = {}
# Jobs that call the language model run in their own lane, so a backlog of slow (CPU) LLM work can never
# occupy every worker slot and starve extraction, transcription or Gmail sync.
LLM_KINDS = ("knowledge", "suggest", "answer", "embed_page")
# Claimed first within their lane: a user is waiting for a chat answer, nobody waits for background knowledge.
PRIORITY_KINDS = ("answer",)
ON_PERMANENT_FAILURE: dict[str, FailureHook] = {}
ON_RETRY: dict[str, FailureHook] = {}
AFTER_JOB: list[Callable[[str], None]] = []  # called with document_id after every job settles


def now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def enqueue(db: Session, kind: str, key: str, document_id: Optional[str], page_id: Optional[str] = None,
            delay_s: float = 0, owner_id: Optional[str] = None, payload: Optional[dict] = None) -> Job:
    """Insert a job unless one with the same idempotency key exists. Caller commits."""
    existing = db.scalar(select(Job).where(Job.idempotency_key == key))
    if existing:
        return existing
    job = Job(kind=kind, idempotency_key=key, document_id=document_id, page_id=page_id, owner_id=owner_id,
              payload=payload,
              max_attempts=get_settings().job_max_attempts,
              run_after=now() + timedelta(seconds=delay_s))
    try:
        with db.begin_nested():
            db.add(job)
            db.flush()
    except IntegrityError:  # concurrent enqueue of the same key
        return db.scalar(select(Job).where(Job.idempotency_key == key))
    return job


def requeue(db: Session, job: Job) -> None:
    job.status, job.attempts, job.run_after, job.last_error = "pending", 0, now(), None
    job.locked_at = job.locked_by = None


def backoff_seconds(attempt: int) -> float:
    s = get_settings()
    base = min(s.job_backoff_max_s, s.job_backoff_base_s * (2 ** max(0, attempt - 1)))
    return base * (0.8 + 0.4 * random.random())


def _kinds_sql(kinds) -> str:
    return ", ".join("'" + k + "'" for k in kinds)  # module constants only, never user input


def claim_next(lane: Optional[str] = None) -> Optional[str]:
    """Claim the next due job. lane: None = any kind, "llm" = LLM_KINDS, "fast" = everything else."""
    engine = get_engine()
    lock = " FOR UPDATE SKIP LOCKED" if engine.dialect.name == "postgresql" else ""
    where = {"llm": f" AND kind IN ({_kinds_sql(LLM_KINDS)})",
             "fast": f" AND kind NOT IN ({_kinds_sql(LLM_KINDS)})"}.get(lane, "")
    sql = text(
        "UPDATE jobs SET status='running', locked_at=:now, locked_by=:w, attempts=attempts+1, updated_at=:now "
        f"WHERE id = (SELECT id FROM jobs WHERE status='pending' AND run_after <= :now{where} "
        f"ORDER BY CASE WHEN kind IN ({_kinds_sql(PRIORITY_KINDS)}) THEN 0 ELSE 1 END, run_after LIMIT 1{lock}) "
        "RETURNING id"
    )
    with engine.begin() as c:
        row = c.execute(sql, {"now": now(), "w": WORKER_ID}).first()
    return row[0] if row else None


def reclaim_stale() -> int:
    """Return crashed/abandoned `running` jobs to the queue."""
    s = get_settings()
    cutoff = now() - timedelta(seconds=s.job_timeout_s + 60)
    with get_engine().begin() as c:
        r = c.execute(text(
            "UPDATE jobs SET status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'pending' END, "
            "last_error = 'worker lost or timed out', locked_at=NULL, locked_by=NULL, run_after=:now, updated_at=:now "
            "WHERE status='running' AND locked_at < :cutoff"), {"now": now(), "cutoff": cutoff})
    return r.rowcount or 0


_executor = ThreadPoolExecutor(max_workers=16, thread_name_prefix="job")


def _call_handler(job_id: str) -> None:
    db = SessionLocal()
    try:
        job = db.get(Job, job_id)
        if job is None:  # document deleted meanwhile (cascade)
            return
        HANDLERS[job.kind](db, job)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def run_job(job_id: str) -> None:
    s = get_settings()
    err: Optional[BaseException] = None
    fut = _executor.submit(_call_handler, job_id)
    try:
        fut.result(timeout=s.job_timeout_s)
    except FutTimeout as e:
        if fut.done():  # the handler itself raised TimeoutError (FutTimeout is builtin TimeoutError on 3.11+)
            err = e
        else:
            # A Python thread cannot be killed: retrying now would run the same work twice in parallel.
            # Fail instead; the user can retry (Re-analyse / Retry AI / ask again) once it is done.
            err = PermanentJobError(f"timed out after {s.job_timeout_s}s (JOB_TIMEOUT_S)")
    except BaseException as e:  # noqa: BLE001
        err = e

    db = SessionLocal()
    try:
        job = db.get(Job, job_id)
        if job is None:
            return
        doc_id = job.document_id
        if err is None:
            job.status, job.last_error = "succeeded", None
        else:
            msg = safe_error(err)
            retryable = not isinstance(err, PermanentJobError) and getattr(err, "retryable", True)
            if retryable and job.attempts < job.max_attempts:
                job.status = "pending"
                job.run_after = now() + timedelta(seconds=backoff_seconds(job.attempts))
                job.last_error = msg
                if job.kind in ON_RETRY:
                    ON_RETRY[job.kind](db, job, msg)
                log.warning("job %s kind=%s attempt=%d failed (%s); retrying", job.id, job.kind, job.attempts,
                            type(err).__name__)
            else:
                job.status, job.last_error = "failed", msg
                if job.kind in ON_PERMANENT_FAILURE:
                    ON_PERMANENT_FAILURE[job.kind](db, job, msg)
                log.error("job %s kind=%s failed permanently after %d attempt(s) (%s)", job.id, job.kind,
                          job.attempts, type(err).__name__)
        job.locked_at = job.locked_by = None
        db.commit()
    finally:
        db.close()
    for hook in AFTER_JOB:
        hook(doc_id)


def run_pending(max_jobs: int = 50) -> int:
    """Process due jobs synchronously; returns number processed. Used by the
    scheduler tick and by tests (`drain`)."""
    reclaim_stale()
    n = 0
    while n < max_jobs:
        jid = claim_next()
        if jid is None:
            break
        run_job(jid)
        n += 1
    return n


def drain(max_rounds: int = 20, include_delayed: bool = True) -> int:
    """Test helper: run until the queue is empty (optionally ignoring backoff delays)."""
    total = 0
    for _ in range(max_rounds):
        if include_delayed:
            with get_engine().begin() as c:
                c.execute(text("UPDATE jobs SET run_after=:n WHERE status='pending'"), {"n": now()})
        done = run_pending()
        total += done
        if done == 0:
            break
    return total


_scheduler = None
_slots: dict[str, threading.BoundedSemaphore] = {}
_dispatch = ThreadPoolExecutor(max_workers=16, thread_name_prefix="dispatch")


def _run_and_release(job_id: str, lane: str) -> None:
    try:
        run_job(job_id)
    except Exception as e:  # never leak a slot
        log.error("job runner failed (%s)", type(e).__name__)
    finally:
        _slots[lane].release()


def _tick() -> None:
    """Fill free slots in each lane with due jobs: WORKER_CONCURRENCY for extraction / transcription / sync,
    WORKER_LLM_CONCURRENCY for language-model jobs."""
    try:
        reclaim_stale()
        for lane, slots in _slots.items():
            while slots.acquire(blocking=False):
                jid = claim_next(lane)
                if jid is None:
                    slots.release()
                    break
                _dispatch.submit(_run_and_release, jid, lane)
    except Exception as e:  # never let the scheduler die
        log.error("worker tick failed (%s)", type(e).__name__)


def _gmail_auto_sync() -> None:
    try:
        from . import gmail
        n = gmail.auto_sync_all()
        if n:
            log.info("gmail auto-sync queued for %d mailbox(es)", n)
    except Exception as e:  # never let the scheduler die
        log.error("gmail auto-sync failed (%s)", type(e).__name__)


def start_worker() -> None:
    global _scheduler
    from apscheduler.schedulers.background import BackgroundScheduler

    global _slots
    if _scheduler is not None:
        return
    s = get_settings()
    _slots = {"fast": threading.BoundedSemaphore(max(1, s.worker_concurrency)),
              "llm": threading.BoundedSemaphore(max(1, s.worker_llm_concurrency))}
    logging.getLogger("apscheduler").setLevel(logging.ERROR)
    _scheduler = BackgroundScheduler(daemon=True)
    _scheduler.add_job(_tick, "interval", seconds=get_settings().worker_poll_seconds,
                       max_instances=1, coalesce=True, id="job-poller")
    if s.gmail_auto_sync_minutes > 0:
        _scheduler.add_job(_gmail_auto_sync, "interval", minutes=s.gmail_auto_sync_minutes,
                           max_instances=1, coalesce=True, id="gmail-auto-sync")
    _scheduler.start()
    log.info("job worker started id=%s", WORKER_ID)


def stop_worker() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
