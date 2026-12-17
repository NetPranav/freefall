"""Freefall MCP tools. The app is the only live input backend."""

import asyncio
import hmac
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import httpx

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings
from mcp.types import ImageContent, TextContent
from starlette.responses import Response
from pydantic import BaseModel, Field

from ..config import load_config
from ..server import Session, socket_path

Mode = Literal["dry-run", "background", "drive", "guide"]


class LocalHTTP(FastMCP):
    def streamable_http_app(self):
        token = os.environ.get("FREEFALL_MCP_TOKEN", "")
        if len(token) < 32 or not token.isascii() or not token.isprintable() or " " in token:
            raise ValueError("Set FREEFALL_MCP_TOKEN to a random token (32+ printable ASCII characters, no spaces)")
        expected = ("Bearer " + token).encode()
        app = super().streamable_http_app()

        def authenticate(next_app):
            async def handle(scope, receive, send):
                if scope["type"] == "http":
                    values = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
                    if len(values) != 1 or not hmac.compare_digest(values[0], expected):
                        return await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(
                            scope, receive, send
                        )
                await next_app(scope, receive, send)

            return handle

        app.add_middleware(authenticate)
        return app


class Decision(BaseModel):
    name: str
    kind: Literal["predicate", "choice", "score"]
    instructions: str
    options: list[str] | None = None
    levels: int | None = Field(None, ge=2, le=10)


def _validate_remote_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"invalid remote brain URL: {url!r}")
    is_loopback = parsed.hostname in ("127.0.0.1", "::1", "localhost")
    if parsed.scheme != "https" and not is_loopback and os.environ.get("FREEFALL_ALLOW_CLEARTEXT_REMOTE") != "1":
        raise ValueError("remote brain URL must use https:// (or set FREEFALL_ALLOW_CLEARTEXT_REMOTE=1)")
    return url


class Bridge:
    def __init__(
        self,
        remote_url: str | None = None,
        remote_token: str | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
    ):
        self.local = None
        url = remote_url or os.environ.get("FREEFALL_BRAIN_RPC_URL")
        self.remote_url = _validate_remote_url(url) if url else None
        self.remote_token = remote_token or os.environ.get("FREEFALL_BRAIN_RPC_TOKEN")
        self._http_client = http_client

    async def close(self):
        if self.local:
            await self.local.close()
            self.local = None

    @staticmethod
    async def _open_windows(path):
        """(reader, writer, token) for the brain's loopback control port, or
        None when no brain is running (missing, stale or malformed endpoint)."""
        try:
            endpoint = json.loads(Path(path).read_text(encoding="utf-8"))
            port, token = int(endpoint["port"]), endpoint["token"]
            if not isinstance(token, str):
                return None
            async with asyncio.timeout(5):
                reader, writer = await asyncio.open_connection("127.0.0.1", port, limit=16 << 20)
        except (OSError, ValueError, KeyError, TypeError, TimeoutError):
            return None
        return reader, writer, token

    async def _call_remote(self, op: str, **args):
        headers = {"Authorization": f"Bearer {self.remote_token}"} if self.remote_token else {}
        payload = {"op": op, "args": args}
        if self._http_client is not None:
            resp = await self._http_client.post(self.remote_url, json=payload, headers=headers)
        else:
            async with httpx.AsyncClient(follow_redirects=False, timeout=30.0) as client:
                resp = await client.post(self.remote_url, json=payload, headers=headers)
        resp.raise_for_status()
        body = resp.json()
        if "error" in body:
            raise ValueError(body["error"])
        return body.get("value")

    async def call(self, op, **args):
        if self.remote_url is not None:
            return await self._call_remote(op, **args)
        path = socket_path(int(os.getenv("FREEFALL_PORT", "8765")))
        conn = None
        if sys.platform == "win32":
            conn = await self._open_windows(path)
        else:
            try:
                reader, writer = await asyncio.open_unix_connection(path, limit=16 << 20)
                conn = reader, writer, None
            except (FileNotFoundError, ConnectionRefusedError):
                pass
        if conn is not None:
            reader, writer, token = conn
            request = dict(op=op, **args)
            if token is not None:
                request["token"] = token
            try:
                writer.write(json.dumps(request).encode() + b"\n")
                await writer.drain()
                response = json.loads(await reader.readline())
            finally:
                writer.close()
            if token is not None and response.get("error") == "unauthorized":
                response = {}  # endpoint file from an older run: use the local session
            if "error" in response:
                raise ValueError(response["error"])
            if "value" in response:
                await self.close()
                return response["value"]
        if not self.local:
            self.local = Session(load_config())
        return await self.local.call(op, **args)


def build(bridge=None, host="127.0.0.1", port=8766, *, http=False):
    bridge = bridge or Bridge()

    @asynccontextmanager
    async def lifespan(server):
        try:
            yield {}
        finally:
            await bridge.close()

    # Resolve the SDK lifespan forward reference before settings validation.
    Settings.model_rebuild()
    server = LocalHTTP if http else FastMCP
    m = server(
        "freefall",
        host=host,
        port=port,
        stateless_http=http,
        lifespan=None if http else lifespan,
    )

    @m.tool()
    async def freefall_observe():
        """Return the latest JPEG, frame sequence, mode, label and task states."""
        data = await bridge.call("observe")
        jpeg = data.pop("jpeg")
        return [
            TextContent(type="text", text=json.dumps(data)),
            ImageContent(type="image", data=jpeg, mimeType="image/jpeg"),
        ]

    @m.tool()
    async def freefall_run_task(
        text: str,
        mode: Mode | None = None,
        provider: str | None = None,
        decider: str | None = None,
    ) -> dict:
        """Start a task in `mode`, or in the app's current mode (Background by default; dry-run
        without the app). Poll freefall_task_status with task_id. Drive needs explicit app consent."""
        return await bridge.call("run_task", text=text, mode=mode, provider=provider, decider=decider)

    @m.tool()
    async def freefall_task_status(id: int) -> dict:
        """Look up one task by numeric ID, including notes and completion state. An ID from
        before the app reconnected is an unknown task, never another one."""
        return await bridge.call("task_status", id=id)

    @m.tool()
    async def freefall_tasks() -> list[dict]:
        """List this session's active, queued, done and stopped tasks."""
        return await bridge.call("tasks")

    @m.tool()
    async def freefall_act(lines: list[str]) -> list[str]:
        """Run validated command lines in order through safety in the current mode. Coordinates are JPEG pixels."""
        return await bridge.call("act", lines=lines)

    @m.tool()
    async def freefall_point(instruction: str) -> list[str]:
        """Hand one short mouse step, e.g. 'Click the "Apply" button', to the pointer lane (Dexter).
        Its clicks, moves and scrolls run through safety in the current mode. Needs FREEFALL_POINTER
        and a client capturing one target app."""
        quoted = instruction.replace("\\", "\\\\").replace('"', '\\"')
        return await bridge.call("act", lines=[f'point "{quoted}"'])

    @m.tool()
    async def freefall_decide(questions: list[Decision]) -> list[dict]:
        """Ask predicate, choice (options) or score (levels) questions about the screen without acting."""
        return await bridge.call("decide", questions=[q.model_dump() for q in questions])

    @m.tool()
    async def freefall_stop() -> dict:
        """Cancel the current task and pending commands. A fresh frame is required to resume."""
        return await bridge.call("stop")

    @m.tool()
    async def freefall_set_mode(mode: Mode) -> dict:
        """Select a supported input mode while idle. Only the app can grant drive consent."""
        return await bridge.call("set_mode", mode=mode)

    @m.tool()
    async def freefall_elements() -> dict:
        """Return the target app's structured accessibility element table (#N ids and summary)."""
        return await bridge.call("elements")

    @m.tool()
    async def freefall_inspect(x: int, y: int, width: int, height: int):
        """Crop and return a zoomed-in JPEG region of the current screen frame."""
        data = await bridge.call("inspect", x=x, y=y, width=width, height=height)
        jpeg = data.pop("jpeg")
        return [
            TextContent(type="text", text=json.dumps(data)),
            ImageContent(type="image", data=jpeg, mimeType="image/jpeg"),
        ]

    @m.tool()
    async def freefall_draw(lines: list[str]) -> list[str]:
        """Draw non-acting Guide overlays (point, circle, arrow, highlight, label, card, clear)."""
        return await bridge.call("draw", lines=lines)

    @m.tool()
    async def freefall_notes(
        action: Literal["list", "add", "remove", "clear"] = "list",
        app: str | None = None,
        text: str | None = None,
    ) -> dict:
        """List, add, remove, or clear per-app notes."""
        match action:
            case "list":
                return await bridge.call("notes_list")
            case "add":
                if not app or not text:
                    raise ValueError("app and text are required for notes add")
                return await bridge.call("notes_add", app=app, text=text)
            case "remove":
                if not app:
                    raise ValueError("app is required for notes remove")
                return await bridge.call("notes_remove", app=app)
            case "clear":
                return await bridge.call("notes_clear")

    @m.tool()
    async def freefall_routines(
        action: Literal["list", "save", "remove", "run"] = "list",
        name: str | None = None,
        plan: dict | None = None,
        args: str | None = None,
        mode: Mode | None = None,
    ) -> dict:
        """List, save, remove, or run saved deterministic routines (with optional args)."""
        match action:
            case "list":
                return await bridge.call("routines_list")
            case "save":
                if not name or not plan:
                    raise ValueError("name and plan are required for routines save")
                return await bridge.call("routines_save", name=name, plan=plan)
            case "remove":
                if not name:
                    raise ValueError("name is required for routines remove")
                return await bridge.call("routines_remove", name=name)
            case "run":
                if not name:
                    raise ValueError("name is required for routines run")
                return await bridge.call("routines_run", name=name, args=args, mode=mode)

    @m.tool()
    async def freefall_set_target(app: str | None = None) -> dict:
        """Bind Private-mode target app (or pass None to clear, unless client-enforced)."""
        return await bridge.call("set_target", app=app)

    @m.tool()
    async def freefall_usage() -> dict:
        """Return live session and daily token counts, estimated USD spend, and budget limits."""
        return await bridge.call("usage")

    @m.tool()
    async def freefall_companion(
        action: Literal["status", "open", "close", "do"] = "status",
        url: str = "",
        task: str = "",
    ) -> dict:
        """Control the half-screen Brave/Chromium CDP companion browser without stealing user focus."""
        if action == "status":
            return await bridge.call("companion_status")
        if action == "open":
            return await bridge.call("companion_open", url=url)
        if action == "close":
            return await bridge.call("companion_close")
        return await bridge.call("companion_do", task=task)

    return m


def run(http, remote=None):
    if not http:
        return build(Bridge(remote_url=remote)).run()
    host, port = http.rsplit(":", 1)
    if host != "127.0.0.1":
        raise ValueError("MCP HTTP requires 127.0.0.1")

    async def serve_http():
        # A shared local brain must survive individual stateless HTTP requests.
        bridge = Bridge(remote_url=remote)
        try:
            await build(bridge, host, int(port), http=True).run_streamable_http_async()
        finally:
            await bridge.close()

    asyncio.run(serve_http())
