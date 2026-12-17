"""Tests for session memory marker, recent_apps tracking, and wake-gated audio."""

from __future__ import annotations

import asyncio

from freefall.config import Config
from freefall.server.session import Session, _SESSION_MEMORY_MARKER


def test_session_memory_marker_skips_memory_hint_but_keeps_recent_apps():
    s = Session(Config(provider="fake:demo"))
    s.memory = _SESSION_MEMORY_MARKER
    s._note_frontmost_app("Hey")
    s._note_frontmost_app("Ghostty")
    s._note_frontmost_app("Safari")
    assert s.recent_apps == ["Safari", "Ghostty"]

    s.last_minimized_app = "Ghostty"
    b = s.brain(planning=True)
    assert not any("<<<USER MEMORY" in h for h in b.hints)
    apps_hints = [h for h in b.hints if "Recent apps on this Mac" in h]
    assert len(apps_hints) == 1
    assert "Safari, Ghostty" in apps_hints[0]
    assert "last minimized/hidden app: Ghostty" in apps_hints[0]


def test_wake_gated_listen_ignores_non_wake_and_strips_wake_phrase(monkeypatch):
    class FakeSTT:
        name = "fake:stt"

        def __init__(self, transcript: str):
            self._transcript = transcript

        async def transcribe(self, pcm: bytes, rate: int) -> str:
            return self._transcript

    started: list[str] = []

    async def fake_start(text: str, *, user: bool = False, **_kw):
        started.append(text)
        return {}

    async def run():
        s = Session(Config(provider="fake:demo", stt="parakeet:v3", wake_word="Hey", wake_window_s=6.0))
        s.start = fake_start  # type: ignore[assignment]
        monkeypatch.setattr("freefall.server.session.heard_speech", lambda pcm, rate: True)

        # Unrelated room chatter with wake=True is ignored silently.
        monkeypatch.setattr("freefall.server.session.make_stt", lambda spec, cfg: FakeSTT("what is for lunch"))
        await s.listen(b"\x01\x00" * 100, wake=True)
        assert started == []

        # "Hey, minimize this application" strips "Hey" and runs the command.
        monkeypatch.setattr(
            "freefall.server.session.make_stt", lambda spec, cfg: FakeSTT("Hey, minimize this application")
        )
        await s.listen(b"\x01\x00" * 100, wake=True)
        assert started == ["minimize this application"]

        # Normal PTT (wake=False) bypasses the wake word gate.
        monkeypatch.setattr("freefall.server.session.make_stt", lambda spec, cfg: FakeSTT("open Safari"))
        await s.listen(b"\x01\x00" * 100, wake=False)
        assert started == ["minimize this application", "open Safari"]

    asyncio.run(run())
