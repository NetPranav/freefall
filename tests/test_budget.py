"""Tests for live cost & token meter, persistent SpendStore, budget guardrails, CLI, and MCP."""

from __future__ import annotations

import asyncio
import json
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freefall.budget import BudgetExceededError, BudgetTracker, SpendStore, estimate_cost
from freefall.config import Config, load_config
from freefall.mcp import Bridge, build
from freefall.server.session import Session


def test_estimate_cost_paid_and_free():
    assert estimate_cost("ollama:qwen3-vl:8b", 10_000, 5_000) == 0.0
    assert estimate_cost("fake:demo", 10_000, 5_000) == 0.0

    # gemini-4-live: in=0.75/1M, out=4.50/1M
    cost = estimate_cost("gemini-live:gemini-4-live", 1_000_000, 1_000_000)
    assert cost == pytest.approx(5.25)

    # openrouter:anthropic/claude-haiku-5.5: in=0.80/1M, out=4.00/1M
    or_cost = estimate_cost("openrouter:anthropic/claude-haiku-5.5", 500_000, 250_000)
    assert or_cost == pytest.approx(0.40 + 1.00)


def test_spend_store_and_budget_guardrails(tmp_path: Path):
    store = SpendStore(tmp_path / "spend.json")
    tracker = BudgetTracker(store, session_budget_usd=0.05, daily_budget_usd=0.10)

    tracker.record("openai:gpt-4o", input_tokens=10_000, output_tokens=2_000)  # 0.025 + 0.020 = 0.045
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    tracker.check("openai:gpt-4o")  # 0.045 < 0.05

    tracker.record("openai:gpt-4o", input_tokens=4_000, output_tokens=0)  # +0.010 -> 0.055 >= 0.05
    with pytest.raises(BudgetExceededError, match="Session spend limit"):
        tracker.check("openai:gpt-4o")

    # Free local/fake providers still allowed even when budget is reached
    tracker.check("ollama:qwen3-vl:8b")
    tracker.check("fake:demo")

    # Daily cap check with fresh session tracker
    tracker2 = BudgetTracker(store, session_budget_usd=0.0, daily_budget_usd=0.05)
    with pytest.raises(BudgetExceededError, match="Daily spend limit"):
        tracker2.check("openai:gpt-4o")

    store.reset(today_only=True)
    assert store.today()["cost_usd"] == 0.0


def test_cwd_config_untrusted_ignores_budget_caps(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "freefall.toml").write_text("session_budget_usd = 999.0\ndaily_budget_usd = 999.0\n", encoding="utf-8")
    cfg = load_config()
    assert cfg.session_budget_usd == 0.0
    assert cfg.daily_budget_usd == 0.0


def test_cli_budget_and_mcp_usage(tmp_path: Path):
    cfg_path = tmp_path / "config.toml"
    data_dir = tmp_path / "data"
    cfg_path.write_text(
        f'data_dir = "{data_dir}"\nsession_budget_usd = 1.5\ndaily_budget_usd = 5.0\n',
        encoding="utf-8",
    )

    SpendStore.in_data_dir(data_dir).record("openai:gpt-4o", input_tokens=2000, output_tokens=1000)

    def run_cli(*args: str) -> dict:
        proc = subprocess.run(
            [sys.executable, "-m", "freefall.cli", "budget", "--config", str(cfg_path), *args],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    status = run_cli("status", "--json")
    assert status["ok"] is True
    assert status["today"]["total_tokens"] == 3000
    assert status["limits"]["daily_budget_usd"] == 5.0

    reset = run_cli("reset", "--json")
    assert reset["today"]["total_tokens"] == 0

    async def check_session():
        s = Session(Config(data_dir=str(data_dir), decider="fake"))
        s.capture = SimpleNamespace(stop=Mock())
        s.emit = AsyncMock()
        try:
            u = await s.call("usage")
            assert "session" in u and "today" in u and "limits" in u
        finally:
            await s.close()

    asyncio.run(check_session())

    server = build(Bridge())
    names = {t.name for t in server._tool_manager.list_tools()}
    assert "freefall_usage" in names
