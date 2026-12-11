"""State persistence helpers. Execution-relevant state lives in SQLite (transactional, one writer at a time); the few remaining
research artefacts are written atomically (temp file in the same directory, fsync, os.replace) so a crash can never leave half a file.
All paths are absolute (derived from the package root), never relative to the working directory."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select

from .database.models import Setting

_write_lock = threading.Lock()


def atomic_write_json(path: Path, obj: Any) -> None:
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _write_lock:
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(obj, f, indent=1, default=str)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)                      # atomic on POSIX: readers see the old file or the new one, never a mix
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data); f.flush(); os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with open(Path(path).resolve()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


class DbJsonStore:
    """A JSON document kept in the `settings` table (SQLite). `legacy_file` is imported once, the first time, if the row does not exist."""

    def __init__(self, db, key: str, legacy_file: Optional[Path] = None):
        self.db, self.key, self.legacy = db, key, legacy_file

    def load(self, default: Any) -> Any:
        with self.db.session() as s:
            row = s.get(Setting, self.key)
            if row is not None:
                return row.value
        if self.legacy:
            v = read_json(self.legacy)
            if v is not None:
                self.save(v)
                return v
        return default

    def save(self, value: Any) -> None:
        value = json.loads(json.dumps(value, default=str))
        with self.db.session() as s:
            row = s.get(Setting, self.key)
            if row is None:
                s.add(Setting(key=self.key, value=value))
            else:
                row.value = value
