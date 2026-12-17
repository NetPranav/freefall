"""Tests for offline fallback to local Ollama model on network failure."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx

from freefall.brain.loop import RunResult, is_network_error
from freefall.config import Config
from freefall.providers.base import ProviderError
from freefall.server.session import Session


def test_is_network_error_classification():
    assert is_network_error(httpx.ConnectError("All connection attempts failed")) is True
    assert is_network_error(httpx.ReadTimeout("timed out")) is True
    assert is_network_error(OSError("nodename nor servname provided, or not known")) is True
    assert is_network_error(TimeoutError("timed out")) is True
    assert is_network_error(ProviderError("HTTP 401 from integrate.api.nvidia.com: Unauthorized")) is False
    assert is_network_error(ProviderError("HTTP 410 from integrate.api.nvidia.com: Gone")) is False
    assert is_network_error(ValueError("bad prompt")) is False


def test_session_plan_falls_back_to_ollama_on_network_error(monkeypatch):
    calls: list[str] = []

    class FakeBrain:
        def __init__(self, spec: str, should_fail: bool, *, network_error: bool = False):
            self.cfg = SimpleNamespace(guide=False)
            self.provider = SimpleNamespace(name=spec)
            self.said: list[str] = []
            self.confirmed: list[str] = []
            self.hints: list[str] = []
            self.private_hints: list[str] = []
            self._should_fail = should_fail
            self._network_error = network_error

        async def run(self, title: str) -> RunResult:
            calls.append(self.provider.name)
            if self._should_fail:
                return RunResult(
                    "error",
                    error="ConnectError: network unreachable",
                    failed_model=self.provider.name,
                    network_error=self._network_error,
                )
            return RunResult("done", summary="minimized locally")

    async def run_case(*, network_error: bool, available: bool, fallback_spec: str):
        calls.clear()
        s = Session(Config(provider="nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b", offline_fallback=fallback_spec))
        s.fresh = lambda **_kw: asyncio.sleep(0)  # type: ignore[assignment]
        s.publish_tasks = lambda *_a, **_kw: asyncio.sleep(0)  # type: ignore[assignment]
        s.label = lambda *_a, **_kw: asyncio.sleep(0)  # type: ignore[assignment]
        emitted: list[tuple[str, dict]] = []

        async def fake_emit(kind, **data):
            emitted.append((kind, data))

        s.emit = fake_emit  # type: ignore[assignment]

        async def fake_avail(_spec: str) -> bool:
            return available

        s._offline_fallback_available = fake_avail  # type: ignore[assignment]
        s.brain = lambda provider=None, **_kw: FakeBrain(provider or s.cfg.provider, should_fail=False)  # type: ignore[assignment]

        t = s.tasks.add("minimize window", activate=True)
        primary = FakeBrain(s.cfg.provider, should_fail=True, network_error=network_error)
        await s.plan(primary, t)
        return list(calls), emitted, s.tasks.get(t.id), list(s.tasks.notes(t.id))

    # Network error + available fallback -> switches to ollama:qwen2.5vl:3b and succeeds.
    c1, e1, task1, notes1 = asyncio.run(run_case(network_error=True, available=True, fallback_spec="ollama:qwen2.5vl:3b"))
    assert c1 == ["nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b", "ollama:qwen2.5vl:3b"]
    assert not any(k == "error" for k, _ in e1)
    assert task1.status == "done"
    assert any("minimized locally" in n for n in notes1)

    # Non-network error (e.g. HTTP 410) -> does NOT fall back.
    c2, e2, _, _ = asyncio.run(run_case(network_error=False, available=True, fallback_spec="ollama:qwen2.5vl:3b"))
    assert c2 == ["nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b"]
    assert any(k == "error" for k, _ in e2)

    # Unavailable Ollama model -> does NOT fall back.
    c3, e3, _, _ = asyncio.run(run_case(network_error=True, available=False, fallback_spec="ollama:qwen2.5vl:3b"))
    assert c3 == ["nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b"]
    assert any(k == "error" for k, _ in e3)

    # Disabled fallback ("") -> does NOT fall back.
    c4, e4, _, _ = asyncio.run(run_case(network_error=True, available=True, fallback_spec=""))
    assert c4 == ["nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b"]
    assert any(k == "error" for k, _ in e4)
