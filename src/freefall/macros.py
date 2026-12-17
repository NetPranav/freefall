"""User-defined instant commands and voice macros (~/.freefall/macros.json)."""

from __future__ import annotations

import json
import os
import re
import tempfile
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .app_notes import _lock_windows, _while_shared, fcntl, msvcrt
from .commands import Command, parse_line

FILE_NAME = "macros.json"
MAX_MACROS = 64
MAX_PHRASE_CHARS = 120
MAX_ACTION_CHARS = 300
MAX_MACRO_LINES = 5
ALLOWED_MACRO_VERBS = frozenset({"press", "open", "type", "wait", "scroll"})

_LEADING_POLITE = re.compile(r"^(?:please\s+|hey\s+freefall[,\s]+|hey[,\s]+|freefall[,\s]+)+", re.I)


class MacroError(ValueError):
    """A voice macro or store operation that failed validation or I/O."""


def normalize_phrase(text: str) -> str:
    """Normalize a spoken or typed phrase for macro lookup."""
    if not isinstance(text, str):
        return ""
    s = unicodedata.normalize("NFC", text).replace("’", "'").strip()
    s = _LEADING_POLITE.sub("", s)
    s = s.rstrip(" .!").strip()
    return " ".join(s.split()).casefold()


def parse_macro_lines(action: str) -> list[str]:
    """Validate and split a macro action string into executable lines."""
    if not isinstance(action, str):
        raise MacroError("macro action must be a string")
    cleaned = " ".join(action.split())
    if not cleaned or len(cleaned) > MAX_ACTION_CHARS or not cleaned.isprintable():
        raise MacroError(f"macro action must be printable and 1-{MAX_ACTION_CHARS} characters")
    parts = [p.strip() for p in cleaned.split(";") if p.strip()]
    if not parts or len(parts) > MAX_MACRO_LINES:
        raise MacroError(f"macro must have 1-{MAX_MACRO_LINES} commands")
    if len(parts) == 1 and parts[0].lower().startswith("run "):
        target = parts[0][4:].strip()
        if not target:
            raise MacroError("macro 'run' needs a routine name")
        return [f"run {target}"]
    for part in parts:
        verb = part.split(None, 1)[0].lower()
        if verb not in ALLOWED_MACRO_VERBS:
            raise MacroError(f"unsupported macro verb {verb!r}; allowed: {', '.join(sorted(ALLOWED_MACRO_VERBS))}, run")
        parsed = parse_line(part, width=1280, height=800)
        if not isinstance(parsed, Command):
            raise MacroError(f"invalid macro command: {part!r}")
    return parts


def _check_phrase(phrase: Any) -> str:
    if not isinstance(phrase, str):
        raise MacroError("macro phrase must be a string")
    cleaned = " ".join(unicodedata.normalize("NFC", phrase).split())
    if not cleaned or len(cleaned) > MAX_PHRASE_CHARS or not cleaned.isprintable():
        raise MacroError(f"macro phrase must be printable and 1-{MAX_PHRASE_CHARS} characters")
    if not normalize_phrase(cleaned):
        raise MacroError("macro phrase cannot be empty")
    return cleaned


def merge_macros(config_macros: dict[str, str], store_macros: dict[str, str]) -> dict[str, str]:
    """Combine config [macros] with persistent MacrosStore (store wins on collision)."""
    merged: dict[str, str] = {}
    for source in (config_macros or {}, store_macros or {}):
        for phrase, action in source.items():
            key = normalize_phrase(phrase)
            if not key:
                continue
            try:
                parse_macro_lines(action)
            except MacroError:
                continue
            merged[key] = action
    return merged


class MacrosStore:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser()

    @classmethod
    def in_data_dir(cls, data_dir: str | Path) -> MacrosStore:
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

    def _read(self) -> dict[str, str]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise MacroError(f"cannot read {self.path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise MacroError(f"cannot read {self.path}: expected JSON object")
        version = raw.get("version", 1)
        if type(version) is not int or version != 1:
            raise MacroError(f"cannot read {self.path}: unsupported macros version")
        macros = raw.get("macros")
        if not isinstance(macros, dict):
            raise MacroError(f"cannot read {self.path}: missing macros table")
        out: dict[str, str] = {}
        seen: set[str] = set()
        for phrase, action in macros.items():
            if len(out) >= MAX_MACROS:
                break
            try:
                p = _check_phrase(phrase)
                parse_macro_lines(action)
            except MacroError:
                continue
            k = normalize_phrase(p)
            if k in seen:
                continue
            seen.add(k)
            out[p] = " ".join(action.split())
        return out

    def _write(self, macros: dict[str, str]) -> None:
        if not macros:
            try:
                _while_shared(self.path.unlink)
            except FileNotFoundError:
                pass
            return
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "macros": macros}, fh, ensure_ascii=False, indent=2)
            _while_shared(lambda: os.replace(tmp, self.path))
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def all(self) -> dict[str, str]:
        return self._read()

    def add(self, phrase: str, action: str) -> tuple[str, str]:
        p = _check_phrase(phrase)
        lines = parse_macro_lines(action)
        cleaned_action = "; ".join(lines)
        k = normalize_phrase(p)
        with self._locked():
            macros = self._read()
            existing = next((ex for ex in macros if normalize_phrase(ex) == k), None)
            if existing is not None:
                del macros[existing]
            elif len(macros) >= MAX_MACROS:
                raise MacroError(f"at most {MAX_MACROS} macros can be saved; remove one first")
            macros[p] = cleaned_action
            self._write(macros)
        return p, cleaned_action

    def remove(self, phrase: str) -> str | None:
        k = normalize_phrase(phrase)
        if not k:
            return None
        with self._locked():
            macros = self._read()
            existing = next((ex for ex in macros if normalize_phrase(ex) == k), None)
            if existing is None:
                return None
            del macros[existing]
            self._write(macros)
        return existing

    def clear(self) -> None:
        with self._locked():
            self._write({})
