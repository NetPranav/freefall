"""Token & cost meter plus configurable session/daily spend guardrails (~/.freefall/spend.json)."""

from __future__ import annotations

import json
import os
import tempfile
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .app_notes import _lock_windows, _while_shared, fcntl, msvcrt
from .config import split_spec
from .live.base import PRICES

FILE_NAME = "spend.json"
MAX_DAYS_KEPT = 30

# $ per 1M tokens (input, output) for planner/decider models not already in live/base.py.
PLANNER_PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-5.5": (0.80, 4.00),
    "claude-haiku-4.5": (0.80, 4.00),
    "claude-sonnet-4": (3.00, 15.00),
    "claude-sonnet-4.5": (3.00, 15.00),
    "claude-opus-4": (15.00, 75.00),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-5": (1.25, 10.00),
    "gpt-5-mini": (0.25, 2.00),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-pro": (1.25, 10.00),
    "deepseek-flash": (0.14, 0.28),
    "deepseek-chat": (0.27, 1.10),
    "deepseek-reasoner": (0.55, 2.19),
}

FREE_VENDORS = frozenset({"fake", "ollama", "lmstudio", "vllm", "local", "heuristic", "none", "whisper-local"})


class BudgetExceededError(RuntimeError):
    """Raised when a configured session or daily spend cap has been reached."""


def is_free_provider(spec: str) -> bool:
    if not spec:
        return False
    vendor, _ = split_spec(spec)
    return vendor in FREE_VENDORS


def _lookup_rates(model_spec: str) -> tuple[float, float] | None:
    if not model_spec or is_free_provider(model_spec):
        return (0.0, 0.0)
    _, model = split_spec(model_spec)
    candidates = [model, model.rsplit("/", 1)[-1]]
    for cand in candidates:
        if cand in PRICES:
            p = PRICES[cand]
            return (p["in_text"], p["out_text"])
        if cand in PLANNER_PRICES:
            return PLANNER_PRICES[cand]
        for known, rates in PLANNER_PRICES.items():
            if cand.startswith(known):
                return rates
        for known, p in PRICES.items():
            if cand.startswith(known):
                return (p["in_text"], p["out_text"])
    return None


def estimate_cost(
    model_spec: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> float:
    """Estimate USD cost for a single call from `model_spec` and token counts."""
    rates = _lookup_rates(model_spec)
    if rates is None:
        return 0.0
    in_rate, out_rate = rates
    return max(0.0, (max(0, input_tokens) * in_rate + max(0, output_tokens) * out_rate) / 1_000_000.0)


def _today_str(day: str | None = None) -> str:
    return day or date.today().isoformat()


class SpendStore:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser()

    @classmethod
    def in_data_dir(cls, data_dir: str | Path) -> SpendStore:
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

    def _read(self) -> dict[str, dict[str, Any]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict) or raw.get("version", 1) != 1:
            return {}
        days = raw.get("days")
        return dict(days) if isinstance(days, dict) else {}

    def _write(self, days: dict[str, dict[str, Any]]) -> None:
        if not days:
            try:
                _while_shared(self.path.unlink)
            except FileNotFoundError:
                pass
            return
        # Prune older days beyond MAX_DAYS_KEPT
        cutoff = (date.today() - timedelta(days=MAX_DAYS_KEPT)).isoformat()
        pruned = {d: v for d, v in sorted(days.items()) if d >= cutoff}
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "days": pruned}, fh, ensure_ascii=False, indent=2)
            _while_shared(lambda: os.replace(tmp, self.path))
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def record(
        self,
        model: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_usd: float | None = None,
        *,
        day: str | None = None,
    ) -> dict[str, Any]:
        in_tok = max(0, int(input_tokens or 0))
        out_tok = max(0, int(output_tokens or 0))
        cost = float(cost_usd) if cost_usd is not None else estimate_cost(model, in_tok, out_tok)
        d = _today_str(day)
        with self._locked():
            days = self._read()
            bucket = days.setdefault(
                d,
                {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "calls": 0, "models": {}},
            )
            bucket["input_tokens"] = int(bucket.get("input_tokens", 0)) + in_tok
            bucket["output_tokens"] = int(bucket.get("output_tokens", 0)) + out_tok
            bucket["cost_usd"] = round(float(bucket.get("cost_usd", 0.0)) + cost, 8)
            bucket["calls"] = int(bucket.get("calls", 0)) + 1
            models = bucket.setdefault("models", {})
            m = models.setdefault(model or "unknown", {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "calls": 0})
            m["input_tokens"] += in_tok
            m["output_tokens"] += out_tok
            m["cost_usd"] = round(float(m.get("cost_usd", 0.0)) + cost, 8)
            m["calls"] += 1
            self._write(days)
            return dict(bucket)

    def today(self, day: str | None = None) -> dict[str, Any]:
        d = _today_str(day)
        return self._read().get(
            d,
            {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "calls": 0, "models": {}},
        )

    def all(self) -> dict[str, dict[str, Any]]:
        return self._read()

    def reset(self, *, today_only: bool = False, day: str | None = None) -> None:
        with self._locked():
            if not today_only:
                self._write({})
                return
            days = self._read()
            days.pop(_today_str(day), None)
            self._write(days)


class BudgetTracker:
    def __init__(
        self,
        store: SpendStore,
        *,
        session_budget_usd: float = 0.0,
        daily_budget_usd: float = 0.0,
    ):
        self.store = store
        self.session_budget_usd = max(0.0, float(session_budget_usd or 0.0))
        self.daily_budget_usd = max(0.0, float(daily_budget_usd or 0.0))
        self.session_input_tokens = 0
        self.session_output_tokens = 0
        self.session_cost_usd = 0.0
        self.session_calls = 0

    def daily_cost_usd(self) -> float:
        return float(self.store.today().get("cost_usd", 0.0))

    def check(self, model_spec: str = "") -> None:
        if is_free_provider(model_spec):
            return
        if self.session_budget_usd > 0 and self.session_cost_usd >= self.session_budget_usd:
            raise BudgetExceededError(
                f"Session spend limit reached (${self.session_cost_usd:.4f} / ${self.session_budget_usd:.2f})"
            )
        daily = self.daily_cost_usd()
        if self.daily_budget_usd > 0 and daily >= self.daily_budget_usd:
            raise BudgetExceededError(f"Daily spend limit reached (${daily:.4f} / ${self.daily_budget_usd:.2f})")

    def record(
        self,
        model_spec: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_usd: float | None = None,
    ) -> dict[str, Any]:
        in_tok = max(0, int(input_tokens or 0))
        out_tok = max(0, int(output_tokens or 0))
        cost = float(cost_usd) if cost_usd is not None else estimate_cost(model_spec, in_tok, out_tok)
        self.session_input_tokens += in_tok
        self.session_output_tokens += out_tok
        self.session_cost_usd = round(self.session_cost_usd + cost, 8)
        self.session_calls += 1
        self.store.record(model_spec, in_tok, out_tok, cost)
        return self.summary()

    def summary(self) -> dict[str, Any]:
        today = self.store.today()
        return {
            "session": {
                "input_tokens": self.session_input_tokens,
                "output_tokens": self.session_output_tokens,
                "total_tokens": self.session_input_tokens + self.session_output_tokens,
                "cost_usd": round(self.session_cost_usd, 6),
                "calls": self.session_calls,
            },
            "today": {
                "input_tokens": int(today.get("input_tokens", 0)),
                "output_tokens": int(today.get("output_tokens", 0)),
                "total_tokens": int(today.get("input_tokens", 0)) + int(today.get("output_tokens", 0)),
                "cost_usd": round(float(today.get("cost_usd", 0.0)), 6),
                "calls": int(today.get("calls", 0)),
                "models": today.get("models", {}),
            },
            "limits": {
                "session_budget_usd": self.session_budget_usd,
                "daily_budget_usd": self.daily_budget_usd,
            },
        }
