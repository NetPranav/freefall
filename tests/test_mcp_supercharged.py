"""Tests for supercharged MCP tools: elements, inspect, draw, notes, routines, set_target, and remote bridge."""

from __future__ import annotations

import asyncio
import base64
import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from PIL import Image

from freefall.config import Config
from freefall.elements import ElementTable
from freefall.mcp import Bridge, build
from freefall.server.session import Session
from freefall.types import Frame


def _jpeg_bytes(w: int = 120, h: int = 80) -> bytes:
    img = Image.new("RGB", (w, h), color=(40, 120, 200))
    buf = BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _session(tmp_path) -> Session:
    cfg = Config(data_dir=str(tmp_path / "data"), decider="fake")
    s = Session(cfg)
    s.capture = SimpleNamespace(stop=Mock())
    s.emit = AsyncMock()
    s.ring.push(Frame(_jpeg_bytes(120, 80), 120, 80, s.clock.now()))
    return s


def test_elements_inspect_and_draw(tmp_path):
    async def run():
        s = _session(tmp_path)
        try:
            empty = await s.call("elements")
            assert empty["available"] is False

            s.target_app = "Safari"
            s.elements.put(
                ElementTable(
                    table="t1",
                    frame_seq=1,
                    width=120,
                    height=80,
                    elements={1: {"id": 1, "role": "AXButton", "title": "Go", "x": 10, "y": 10, "w": 30, "h": 20}},
                )
            )
            els = await s.call("elements")
            assert els["available"] is True
            assert els["target_app"] == "Safari"
            assert len(els["elements"]) == 1
            assert '#1 button "Go"' in els["summary"]

            crop = await s.call("inspect", x=10, y=10, width=40, height=30)
            assert crop["width"] == 40 and crop["height"] == 30
            raw = base64.b64decode(crop["jpeg"])
            with Image.open(BytesIO(raw)) as im:
                assert im.size == (40, 30)

            with pytest.raises(ValueError, match="outside frame"):
                await s.call("inspect", x=500, y=500, width=20, height=20)

            # draw accepts non-acting overlay commands, refuses acting commands
            res = await s.call("draw", lines=["circle 50 40 12", "clear"])
            assert len(res) == 2
            with pytest.raises(ValueError, match="non-acting overlay"):
                await s.call("draw", lines=["click 50 40"])
        finally:
            await s.close()

    asyncio.run(run())


def test_notes_routines_and_set_target(tmp_path):
    async def run():
        s = _session(tmp_path)
        try:
            added = await s.call("notes_add", app="Mail", text="Sign with Best")
            assert added["app"] == "Mail"
            listed = await s.call("notes_list")
            assert listed["apps"] == {"Mail": ["Sign with Best"]}
            assert (await s.call("notes_remove", app="Mail"))["removed"] == "Mail"
            assert (await s.call("notes_clear"))["cleared"] is True

            plan = {
                "request": "search for Jev",
                "target": "Directory",
                "steps": [{"action": "press", "role": "AXButton", "label": "Go"}],
            }
            saved = await s.call("routines_save", name="Go", plan=plan)
            assert saved["name"] == "Go"
            rlist = await s.call("routines_list")
            assert len(rlist["saved"]) == 1
            assert (await s.call("routines_remove", name="Go"))["removed"] is True

            bound = await s.call("set_target", app="Notes")
            assert bound["target_app"] == "Notes" and bound["capture_mode"] == "app"
            s.local = False
            with pytest.raises(ValueError, match="cannot change or widen"):
                await s.call("set_target", app=None)
        finally:
            await s.close()

    asyncio.run(run())


def test_remote_bridge_and_mcp_tool_registration(tmp_path):
    with pytest.raises(ValueError, match="https://"):
        Bridge(remote_url="http://example.com:8766/rpc")

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer secret-token"
        body = json.loads(request.content)
        return httpx.Response(200, json={"value": {"ok": True, "op": body["op"]}})

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            bridge = Bridge(remote_url="https://brain.example.com/rpc", remote_token="secret-token", http_client=client)
            res = await bridge.call("elements")
            assert res == {"ok": True, "op": "elements"}
        finally:
            await client.aclose()

    asyncio.run(run())

    # Verify all 15 tools register cleanly on FastMCP
    server = build(Bridge())
    names = {t.name for t in server._tool_manager.list_tools()}
    assert {
        "freefall_observe",
        "freefall_run_task",
        "freefall_task_status",
        "freefall_tasks",
        "freefall_act",
        "freefall_point",
        "freefall_decide",
        "freefall_stop",
        "freefall_set_mode",
        "freefall_elements",
        "freefall_inspect",
        "freefall_draw",
        "freefall_notes",
        "freefall_routines",
        "freefall_set_target",
    }.issubset(names)
