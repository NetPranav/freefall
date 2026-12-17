"""Tests for the Half-Screen 2-Cursor Brave CDP Companion (TODO #9)."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from freefall.browser_cdp import (
    CompanionBrowser,
    classify_companion_request,
    parse_companion_lines,
    run_companion_task,
)
from freefall.config import Config


def test_parse_companion_lines():
    raw = """
    goto "https://youtube.com"
    click #3
    click 200 350
    type #4 "lofi beats" enter
    type "hello world"
    scroll down 600
    key Space
    back
    say "Playing now"
    done "Started the video"
    """
    cmds = parse_companion_lines(raw)
    assert [(c.verb, c.args) for c in cmds] == [
        ("goto", {"url": "https://youtube.com"}),
        ("click_el", {"id": 3}),
        ("click_xy", {"x": 200, "y": 350}),
        ("type_el", {"id": 4, "text": "lofi beats", "submit": True}),
        ("type_text", {"text": "hello world", "submit": False}),
        ("scroll", {"direction": "down", "amount": 600}),
        ("key", {"name": "space"}),
        ("back", {}),
        ("say", {"text": "Playing now"}),
        ("done", {"summary": "Started the video"}),
    ]


def test_classify_companion_request():
    assert classify_companion_request("open companion browser", False) == ("open", "")
    assert classify_companion_request("split screen", False) == ("open", "")
    assert classify_companion_request("open youtube in companion", False) == ("open", "https://www.youtube.com")
    assert classify_companion_request("close companion", True) == ("close", "")
    assert classify_companion_request("play the first video in companion", False) == (
        "do",
        "play the first video in companion",
    )
    # Auto-routes web tasks when companion is open, without hijacking desktop/terminal tasks.
    assert classify_companion_request("play the first youtube video", True) == ("do", "play the first youtube video")
    assert classify_companion_request("play the first youtube video", False) is None
    assert classify_companion_request("minimize this application", True) is None
    assert classify_companion_request("type hello in terminal", True) is None

    # Split-screen workspace mode: automatically routes websites to right-half companion, leaves native apps alone.
    assert classify_companion_request("open youtube", False, split_screen=True) == ("open", "https://www.youtube.com")
    assert classify_companion_request("open the youtube", False, split_screen=True) == ("open", "https://www.youtube.com")
    assert classify_companion_request("open github.com", False, split_screen=True) == ("open", "https://github.com")
    assert classify_companion_request("open youtube and play the first video", False, split_screen=True) == (
        "do",
        "open youtube and play the first video",
    )
    assert classify_companion_request("play the first youtube video", False, split_screen=True) == (
        "do",
        "play the first youtube video",
    )
    assert classify_companion_request("open photo booth", False, split_screen=True) is None
    assert classify_companion_request("open notes", False, split_screen=True) is None
    assert classify_companion_request("minimize this application", True, split_screen=True) is None
    assert classify_companion_request("type hello in terminal", True, split_screen=True) is None


def test_split_screen_session_routes_websites_and_native_apps(monkeypatch):
    from freefall.server.session import Session

    cfg = Config(provider="fake:demo", split_screen_workspace=True)
    session = Session(cfg)
    session.modes = {"dry-run", "background", "drive"}
    session.consent = True

    companion_calls: list[tuple[str, str]] = []
    instant_calls: list[tuple[str, str]] = []

    async def fake_run_companion(t, kind, payload):
        companion_calls.append((kind, payload))
        session.tasks.done(t.id)
        session.current = None

    def fake_start_instant(text, intent, mode=None, decider=None, user=False):
        instant_calls.append((intent.kind, intent.text))
        t = session.tasks.add(text, activate=True)
        session.tasks.done(t.id)
        session.current = None
        return session.describe(t)

    monkeypatch.setattr(session, "run_companion", fake_run_companion)
    monkeypatch.setattr(session, "start_instant", fake_start_instant)

    async def run():
        await session.start("open the youtube", mode="drive", user=True)
        await session.job
        await session.start("open Photo Booth", mode="drive", user=True)

    asyncio.run(run())
    assert companion_calls == [("open", "https://www.youtube.com")]
    assert instant_calls == [("open", "Photo Booth")]


def test_run_companion_task_and_password_safety(monkeypatch):
    class FakeBrowser(CompanionBrowser):
        def __init__(self):
            super().__init__(port=9222, data_dir="/tmp")
            self.clicks: list[tuple[float, float]] = []

        async def ensure_open(self, url=None):
            return {"open": True}

        async def dom_snapshot(self, max_items: int = 60):
            return {
                "url": "https://www.youtube.com",
                "title": "YouTube",
                "viewport": {"w": 704, "h": 850},
                "elements": [
                    {"id": 1, "role": "link", "text": "First Cool Video", "x": 210, "y": 320, "w": 200, "h": 30, "is_password": False},
                    {"id": 2, "role": "input", "text": "[password]", "x": 150, "y": 400, "w": 180, "h": 30, "is_password": True},
                ],
            }

        async def screenshot_jpeg(self):
            return b"\xff\xd8\xff\xd9"

        async def click_xy(self, x: float, y: float):
            self.clicks.append((x, y))

    async def fake_stream(cfg, spec, msgs, frame):
        return 'click #1\ndone "Clicked First Cool Video"'

    monkeypatch.setattr("freefall.browser_cdp._stream_companion", fake_stream)
    b = FakeBrowser()
    res = asyncio.run(run_companion_task(b, "play the first video", Config(provider="fake:demo")))
    assert res.status == "done"
    assert res.summary == "Clicked First Cool Video"
    assert b.clicks == [(210, 320)]

    # Offline fallback on ReadTimeout
    calls: list[str] = []

    async def flaky_stream(cfg, spec, msgs, frame):
        calls.append(spec)
        if spec.startswith("nvidia:"):
            raise httpx.ReadTimeout("timed out")
        return 'done "Recovered locally"'

    monkeypatch.setattr("freefall.browser_cdp._stream_companion", flaky_stream)
    res2 = asyncio.run(
        run_companion_task(
            b,
            "play the first video",
            Config(provider="nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b", offline_fallback="ollama:qwen2.5vl:3b"),
        )
    )
    assert res2.status == "done"
    assert calls == ["nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b", "ollama:qwen2.5vl:3b"]

    # Password field refusal
    with pytest.raises(ValueError, match="password"):
        asyncio.run(b.type_text("secret", element={"x": 150, "y": 400, "is_password": True}))
