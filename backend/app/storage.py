"""Blob storage for original uploads and rendered page images.

local: files under LOCAL_STORAGE_DIR (development / docker-compose)
gcs:   Google Cloud Storage bucket (production on Cloud Run)
Keys are generated server-side ("<owner>/<doc>/...") - never derived from user filenames.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol

from .config import get_settings


class Storage(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete_prefix(self, prefix: str) -> int: ...


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root not in p.parents and p != self.root:
            raise ValueError("invalid storage key")
        return p

    def put(self, key: str, data: bytes, content_type: str) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, p)  # atomic -> idempotent re-writes are safe

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete_prefix(self, prefix: str) -> int:
        base = self._path(prefix)
        if not base.exists():
            return 0
        n = 0
        for f in sorted(base.rglob("*"), reverse=True):
            if f.is_file():
                f.unlink()
                n += 1
            else:
                f.rmdir()
        base.rmdir()
        return n


class GCSStorage:
    def __init__(self, bucket: str):
        from google.cloud import storage as gcs  # imported lazily; optional dependency

        self.bucket = gcs.Client().bucket(bucket)

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self.bucket.blob(key).upload_from_string(data, content_type=content_type)

    def get(self, key: str) -> bytes:
        return self.bucket.blob(key).download_as_bytes()

    def delete_prefix(self, prefix: str) -> int:
        blobs = list(self.bucket.list_blobs(prefix=prefix.rstrip("/") + "/"))
        for b in blobs:
            b.delete()
        return len(blobs)


_storage: Storage | None = None


def get_storage() -> Storage:
    global _storage
    if _storage is None:
        s = get_settings()
        _storage = GCSStorage(s.gcs_bucket) if s.storage_backend == "gcs" else LocalStorage(s.local_storage_dir)
    return _storage


def set_storage(st: Storage | None) -> None:
    global _storage
    _storage = st


def doc_prefix(owner_id: str, doc_id: str) -> str:
    return f"{owner_id}/{doc_id}"
