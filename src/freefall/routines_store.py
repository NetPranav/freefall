"""Owner-only persistent store for saved routines (~/.freefall/routines.json)."""

from __future__ import annotations

import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .app_notes import _lock_windows, _while_shared, fcntl, msvcrt
from .tasks.routines import Routine

FILE_NAME = "routines.json"
MAX_ROUTINES = 32
MAX_NAME_CHARS = 80


class RoutineStoreError(ValueError):
    """A routine or store operation that failed validation or I/O."""


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _check_name(name: Any) -> str:
    if not isinstance(name, str):
        raise RoutineStoreError("invalid routine name")
    cleaned = " ".join(name.split())
    if not cleaned or len(cleaned) > MAX_NAME_CHARS or not cleaned.isprintable():
        raise RoutineStoreError(f"routine name must be printable and 1-{MAX_NAME_CHARS} characters")
    return cleaned


class RoutinesStore:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser()

    @classmethod
    def in_data_dir(cls, data_dir: str | Path) -> RoutinesStore:
        return cls(Path(data_dir).expanduser() / FILE_NAME)

    @contextmanager
    def _locked(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path.with_name(self.path.name + ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            elif msvcrt is not None:
                _lock_windows(fd)
                try:
                    yield
                finally:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                yield
        finally:
            os.close(fd)

    def _read(self) -> list[dict[str, Any]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            raise RoutineStoreError(f"cannot read {self.path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise RoutineStoreError(f"cannot read {self.path}: expected JSON object")
        version = raw.get("version", 1)
        if type(version) is not int or version != 1:
            raise RoutineStoreError(f"cannot read {self.path}: unsupported routines version")
        rows = raw.get("routines")
        if not isinstance(rows, list):
            raise RoutineStoreError(f"cannot read {self.path}: missing routines list")
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for row in rows:
            if len(out) >= MAX_ROUTINES or not isinstance(row, dict) or set(row) != {"name", "plan"}:
                continue
            try:
                name = _check_name(row["name"])
                k = _key(name)
                if k in seen:
                    continue
                plan = Routine.read(row["plan"]).payload()
            except (RoutineStoreError, ValueError):
                continue
            seen.add(k)
            out.append({"name": name, "plan": plan})
        return out

    def _write(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            try:
                _while_shared(self.path.unlink)
            except FileNotFoundError:
                pass
            return
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "routines": rows}, fh, ensure_ascii=False, indent=2)
            _while_shared(lambda: os.replace(tmp, self.path))
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def list(self) -> list[dict[str, Any]]:
        return self._read()

    def get(self, name: str) -> dict[str, Any] | None:
        k = _key(_check_name(name))
        return next((row for row in self._read() if _key(row["name"]) == k), None)

    def save(self, name: str, plan: dict[str, Any]) -> dict[str, Any]:
        cleaned = _check_name(name)
        try:
            validated = Routine.read(plan).payload()
        except ValueError as exc:
            raise RoutineStoreError(str(exc)) from exc
        entry = {"name": cleaned, "plan": validated}
        k = _key(cleaned)
        with self._locked():
            rows = self._read()
            idx = next((i for i, r in enumerate(rows) if _key(r["name"]) == k), None)
            if idx is not None:
                rows[idx] = entry
            else:
                if len(rows) >= MAX_ROUTINES:
                    raise RoutineStoreError(f"at most {MAX_ROUTINES} routines can be saved; remove one first")
                rows.append(entry)
            self._write(rows)
        return entry

    def remove(self, name: str) -> bool:
        k = _key(_check_name(name))
        with self._locked():
            rows = self._read()
            kept = [r for r in rows if _key(r["name"]) != k]
            if len(kept) == len(rows):
                return False
            self._write(kept)
        return True

    def clear(self) -> None:
        with self._locked():
            self._write([])
