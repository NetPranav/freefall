"""Half-Screen 2-Cursor Brave/Chromium CDP Companion (TODO #9).

Drives a dedicated browser window on the right 50% of the screen over
loopback Chrome DevTools Protocol (CDP), rendering a 2nd glowing virtual cursor
inside the page without moving the user's real macOS mouse or stealing focus.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import websockets

from .brain.loop import RunResult, is_network_error
from .brain.prompt import plain_note
from .config import split_spec
from .open_links import instant_link
from .providers import get_provider
from .providers.base import Frame, Message

DEFAULT_CDP_PORT = 9222

_CHROMIUM_CANDIDATES = (
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Arc.app/Contents/MacOS/Arc",
)

_DESTRUCTIVE_WORDS = re.compile(
    r"\b(buy|purchase|pay|checkout|order|delete|remove|erase|unsubscribe|transfer|send money|submit payment)\b",
    re.I,
)

_COMPANION_OPEN_RX = re.compile(
    r"^(?:open|launch|start|show)\s+(?:the\s+)?(?:companion(?:\s+browser)?|split[\s-]*screen(?:\s+browser)?|right[\s-]*half\s+browser)$"
    r"|^split[\s-]*screen$",
    re.I,
)
_COMPANION_CLOSE_RX = re.compile(
    r"^(?:close|stop|exit|quit)\s+(?:the\s+)?(?:companion(?:\s+browser)?|split[\s-]*screen(?:\s+browser)?)$",
    re.I,
)
_COMPANION_EXPLICIT_RX = re.compile(
    r"\b(?:in|on|using)\s+(?:the\s+)?(?:companion(?:\s+browser)?|split[\s-]*screen|right[\s-]*half(?:\s+of\s+(?:the\s+)?screen)?)\b",
    re.I,
)
_DESKTOP_ONLY_RX = re.compile(
    r"\b(terminal|finder|notes|settings|preferences|minimize|hide|vs\s*code|cursor|antigravity|xcode|"
    r"switch\s+back|bring\s+(?:it|that)\s+back|reopen\s+it)\b",
    re.I,
)
_WEB_TASK_RX = re.compile(
    r"\b(youtube|video|play|pause|resume|skip|mute|search|google|website|webpage|page|tab|scroll|"
    r"click|subscribe|next\s+video|previous\s+video|back|http|https)\b|\.(?:com|org|net|io|dev|ai)\b",
    re.I,
)
_KNOWN_SITES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "github": "https://github.com",
    "gmail": "https://mail.google.com",
    "reddit": "https://www.reddit.com",
    "wikipedia": "https://en.wikipedia.org",
    "chatgpt": "https://chatgpt.com",
    "spotify": "https://open.spotify.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "netflix": "https://www.netflix.com",
    "amazon": "https://www.amazon.com",
    "linkedin": "https://www.linkedin.com",
    "whatsapp": "https://web.whatsapp.com",
    "discord": "https://discord.com/app",
    "instagram": "https://www.instagram.com",
}
_POLITE_PREFIX_RX = re.compile(
    r"^(?:please\s+|hey\s+freefall[,\s]+|freefall[,\s]+|hey[,\s]+|i\s+want\s+you\s+to\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+)+",
    re.I,
)
_SITE_OPEN_RX = re.compile(r"^(?:open|launch|go\s+to|visit|load|show)\s+(?:the\s+)?(.+)$", re.I)
_KNOWN_SITE_WORD_RX = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in sorted(_KNOWN_SITES, key=len, reverse=True) if k != "x") + r")\b"
    r"|https?://\S+|\b[\w.-]+\.(?:com|org|net|io|dev|ai)\b",
    re.I,
)

_KEY_CODES = {
    "enter": ("Enter", "Enter", 13),
    "return": ("Enter", "Enter", 13),
    "space": (" ", "Space", 32),
    "escape": ("Escape", "Escape", 27),
    "esc": ("Escape", "Escape", 27),
    "backspace": ("Backspace", "Backspace", 8),
    "tab": ("Tab", "Tab", 9),
    "arrowdown": ("ArrowDown", "ArrowDown", 40),
    "down": ("ArrowDown", "ArrowDown", 40),
    "arrowup": ("ArrowUp", "ArrowUp", 38),
    "up": ("ArrowUp", "ArrowUp", 38),
}


def find_chromium_binary() -> Path | None:
    env_bin = os.environ.get("FREEFALL_COMPANION_BROWSER", "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_file():
            return p
    for raw in _CHROMIUM_CANDIDATES:
        p = Path(raw)
        if p.is_file():
            return p
    return None


def right_half_bounds() -> tuple[int, int, int, int]:
    """Return `(x, y, width, height)` in top-left screen points for the right 50%."""
    if sys.platform == "darwin":
        try:
            import AppKit

            screens = AppKit.NSScreen.screens()
            screen = AppKit.NSScreen.mainScreen() or (screens[0] if screens else None)
            if screen is not None:
                vf = screen.visibleFrame()
                primary_h = screens[0].frame().size.height if screens else screen.frame().size.height
                left_w = int(vf.size.width // 2)
                w = max(480, int(vf.size.width) - left_w)
                x = int(vf.origin.x + left_w)
                # Convert AppKit bottom-left origin to top-left display coordinates.
                top_y = max(25, int(primary_h - (vf.origin.y + vf.size.height)))
                h = max(420, int(vf.size.height))
                return (x, top_y, w, h)
        except Exception:
            pass
    return (704, 25, 704, 850)


def _normalize_url(raw: str) -> str:
    url = raw.strip()
    if not url:
        raise ValueError("empty URL")
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"unsupported URL scheme: {url!r}")
    return url


def extract_site_url(text: str) -> str | None:
    """Return an HTTP(S) URL if `text` is a simple 'open <site/url>' request, else None."""
    cleaned = _POLITE_PREFIX_RX.sub("", " ".join(str(text).split()).strip())
    cleaned = re.sub(r"\s+please[.!]*$", "", cleaned, flags=re.I).rstrip(" .!").strip()
    m = _SITE_OPEN_RX.match(cleaned)
    if not m:
        return None
    target = m.group(1).strip().strip("\"'")
    target = re.sub(r"\s+(?:website|site|page)$", "", target, flags=re.I).strip()
    if not target or any(c.isspace() for c in target):
        return None
    low = target.casefold()
    if low in _KNOWN_SITES:
        return _KNOWN_SITES[low]
    link = instant_link(target)
    if link and link.startswith(("https://", "http://")):
        return link
    return None


def _initial_url_for_task(task: str) -> str | None:
    m = _KNOWN_SITE_WORD_RX.search(task)
    if not m:
        return None
    token = m.group(0).strip().rstrip(".,!?")
    low = token.casefold()
    if low in _KNOWN_SITES:
        return _KNOWN_SITES[low]
    try:
        return _normalize_url(token)
    except Exception:
        return None


def classify_companion_request(
    text: str, companion_open: bool, *, split_screen: bool = False
) -> tuple[str, str] | None:
    """Classify `text` as a companion browser action or `None` for normal desktop mode."""
    cleaned = " ".join(str(text).split()).strip()
    if not cleaned:
        return None
    low = cleaned.casefold()
    if _COMPANION_OPEN_RX.match(low):
        return ("open", "")
    if _COMPANION_CLOSE_RX.match(low):
        return ("close", "")
    if _COMPANION_EXPLICIT_RX.search(low):
        if m := re.search(r"\bopen\s+(https?://\S+|[\w.-]+\.(?:com|org|net|io|dev|ai)\S*|youtube)\b", low):
            target = m.group(1)
            url = "https://www.youtube.com" if target == "youtube" else _normalize_url(target)
            if re.fullmatch(
                r"(?:open|launch)\s+\S+\s+(?:in|on|using)\s+(?:the\s+)?(?:companion(?:\s+browser)?|split[\s-]*screen|right[\s-]*half.*)",
                low,
            ):
                return ("open", url)
        return ("do", cleaned)
    if split_screen and not _DESKTOP_ONLY_RX.search(low):
        if site_url := extract_site_url(cleaned):
            return ("open", site_url)
        if _KNOWN_SITE_WORD_RX.search(low):
            return ("do", cleaned)
    if companion_open and _WEB_TASK_RX.search(low) and not _DESKTOP_ONLY_RX.search(low):
        return ("do", cleaned)
    return None


@dataclass(frozen=True)
class CompanionCommand:
    verb: str
    args: dict[str, Any]
    raw: str


def parse_companion_lines(text: str) -> list[CompanionCommand]:
    """Parse compact CDP companion commands from model output."""
    cmds: list[CompanionCommand] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("```"):
            continue
        try:
            tokens = shlex.split(line)
        except ValueError:
            tokens = line.split()
        if not tokens:
            continue
        verb = tokens[0].lower()
        rest = tokens[1:]
        if verb == "goto" and rest:
            cmds.append(CompanionCommand("goto", {"url": rest[0]}, line))
        elif verb == "click" and rest:
            if rest[0].startswith("#") and rest[0][1:].isdigit():
                cmds.append(CompanionCommand("click_el", {"id": int(rest[0][1:])}, line))
            elif len(rest) >= 2 and rest[0].lstrip("-").isdigit() and rest[1].lstrip("-").isdigit():
                cmds.append(CompanionCommand("click_xy", {"x": int(rest[0]), "y": int(rest[1])}, line))
        elif verb == "type" and rest:
            submit = False
            if rest[-1].lower() in {"enter", "return", "submit"} and len(rest) >= 2:
                submit = True
                rest = rest[:-1]
            if rest[0].startswith("#") and rest[0][1:].isdigit() and len(rest) >= 2:
                cmds.append(
                    CompanionCommand("type_el", {"id": int(rest[0][1:]), "text": " ".join(rest[1:]), "submit": submit}, line)
                )
            elif rest:
                cmds.append(CompanionCommand("type_text", {"text": " ".join(rest), "submit": submit}, line))
        elif verb == "scroll" and rest:
            direction = rest[0].lower()
            if direction in {"up", "down"}:
                amount = int(rest[1]) if len(rest) >= 2 and rest[1].isdigit() else 500
                cmds.append(CompanionCommand("scroll", {"direction": direction, "amount": max(50, min(3000, amount))}, line))
        elif verb == "key" and rest:
            cmds.append(CompanionCommand("key", {"name": rest[0].lower()}, line))
        elif verb == "back":
            cmds.append(CompanionCommand("back", {}, line))
        elif verb == "say" and rest:
            cmds.append(CompanionCommand("say", {"text": " ".join(rest)}, line))
        elif verb == "done":
            cmds.append(CompanionCommand("done", {"summary": " ".join(rest) if rest else "done"}, line))
    return cmds


_DOM_EXTRACT_JS = r"""
(() => {
  const maxItems = %d;
  const vw = window.innerWidth || 700;
  const vh = window.innerHeight || 800;
  const sel = 'a, button, input, textarea, select, [role="button"], [role="link"], [role="tab"], [role="textbox"], [contenteditable="true"], ytd-video-renderer #video-title, ytd-rich-item-renderer #video-title';
  const nodes = Array.from(document.querySelectorAll(sel));
  const out = [];
  const seen = new Set();
  for (const el of nodes) {
    if (out.length >= maxItems) break;
    const rect = el.getBoundingClientRect();
    if (rect.width < 8 || rect.height < 8) continue;
    if (rect.bottom < 0 || rect.top > vh || rect.right < 0 || rect.left > vw) continue;
    const style = window.getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none' || parseFloat(style.opacity || '1') < 0.05) continue;
    const tag = (el.tagName || '').toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    const isPassword = tag === 'input' && type === 'password';
    const rawText = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('placeholder') || el.value || '').trim();
    const text = isPassword ? '[password]' : rawText.replace(/\s+/g, ' ').slice(0, 80);
    if (!text && tag !== 'input' && tag !== 'textarea') continue;
    const x = Math.round(rect.left + rect.width / 2);
    const y = Math.round(rect.top + rect.height / 2);
    const key = `${Math.round(x / 8)}:${Math.round(y / 8)}:${text.slice(0, 24)}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({
      id: out.length + 1,
      role: el.getAttribute('role') || tag,
      text: text || tag,
      x, y,
      w: Math.round(rect.width),
      h: Math.round(rect.height),
      is_password: isPassword
    });
  }
  return { url: location.href, title: document.title || '', viewport: { w: vw, h: vh }, elements: out };
})()
"""


_CURSOR_JS = r"""
((x, y, clicking) => {
  const root = document.documentElement || document.body;
  if (!root) return;
  let el = document.getElementById('__hey_companion_cursor__');
  if (!el) {
    el = document.createElement('div');
    el.id = '__hey_companion_cursor__';
    el.style.cssText = 'position:fixed;left:0;top:0;width:24px;height:24px;pointer-events:none;z-index:2147483647;transition:transform 0.14s ease-out;filter:drop-shadow(0 2px 6px rgba(255,98,51,0.75));';
    el.innerHTML = '<svg viewBox="0 0 24 24" width="24" height="24"><path d="M3 2 L19 11 L12 13 L9 20 Z" fill="#FF6233" stroke="#FFFFFF" stroke-width="1.6"/></svg>';
    root.appendChild(el);
  }
  el.style.transform = `translate3d(${Math.round(x)}px, ${Math.round(y)}px, 0) scale(${clicking ? 0.86 : 1})`;
  if (clicking) {
    const rip = document.createElement('div');
    rip.style.cssText = `position:fixed;left:${Math.round(x - 14)}px;top:${Math.round(y - 14)}px;width:28px;height:28px;border-radius:50%;border:2px solid #FF6233;background:rgba(255,98,51,0.22);pointer-events:none;z-index:2147483646;transition:transform 0.35s ease-out,opacity 0.35s ease-out;`;
    root.appendChild(rip);
    requestAnimationFrame(() => { rip.style.transform = 'scale(1.8)'; rip.style.opacity = '0'; });
    setTimeout(() => rip.remove(), 380);
  }
})(%d, %d, %s)
"""


class CompanionBrowser:
    """Manages a dedicated right-half Brave/Chromium window over loopback CDP."""

    def __init__(self, *, port: int = DEFAULT_CDP_PORT, data_dir: str | Path = "~/.freefall"):
        self.port = int(port)
        self.data_dir = Path(data_dir).expanduser()
        self.profile_dir = self.data_dir / "companion-browser"
        self.proc: subprocess.Popen | None = None
        self._msg_id = 0

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def _targets(self, timeout_s: float = 0.5) -> list[dict[str, Any]]:
        try:
            async with httpx.AsyncClient(timeout=timeout_s) as client:
                resp = await client.get(f"{self.base_url}/json/list")
                if resp.status_code != 200:
                    return []
                data = resp.json()
                return [t for t in data if isinstance(t, dict) and t.get("type") == "page"]
        except Exception:
            return []

    async def is_open(self) -> bool:
        return bool(await self._targets(timeout_s=0.35))

    async def _active_target(self) -> dict[str, Any] | None:
        pages = await self._targets(timeout_s=1.0)
        return pages[0] if pages else None

    async def ensure_open(self, url: str | None = None) -> dict[str, Any]:
        """Launch Brave/Chrome on the right half if needed, returning target metadata."""
        target_url = _normalize_url(url) if url else None
        pages = await self._targets(timeout_s=0.5)
        if not pages:
            binary = find_chromium_binary()
            if binary is None:
                raise RuntimeError("No Brave/Chrome browser found for companion mode")
            self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.profile_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            x, y, w, h = right_half_bounds()
            start_url = target_url or "https://www.youtube.com"
            args = [
                str(binary),
                f"--remote-debugging-port={self.port}",
                "--remote-debugging-address=127.0.0.1",
                f"--user-data-dir={self.profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                f"--window-position={x},{y}",
                f"--window-size={w},{h}",
                start_url,
            ]
            self.proc = subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            for _ in range(40):
                pages = await self._targets(timeout_s=0.4)
                if pages:
                    break
                await asyncio.sleep(0.2)
            if not pages:
                raise RuntimeError(f"Companion browser did not open CDP on {self.base_url}")
        elif target_url:
            await self.navigate(target_url)

        await self._snap_right_half(pages[0]["id"])
        return {
            "open": True,
            "port": self.port,
            "url": pages[0].get("url", ""),
            "title": pages[0].get("title", ""),
            "bounds": list(right_half_bounds()),
        }

    async def _snap_right_half(self, target_id: str) -> None:
        x, y, w, h = right_half_bounds()
        try:
            win = await self.cdp("Browser.getWindowForTarget", {"targetId": target_id})
            wid = win.get("windowId")
            if wid is not None:
                await self.cdp(
                    "Browser.setWindowBounds",
                    {"windowId": wid, "bounds": {"left": x, "top": y, "width": w, "height": h, "windowState": "normal"}},
                )
        except Exception:
            pass

    async def close(self) -> bool:
        pages = await self._targets(timeout_s=0.4)
        closed = False
        if pages:
            try:
                await self.cdp("Browser.close")
                closed = True
            except Exception:
                pass
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            closed = True
        self.proc = None
        return closed

    async def cdp(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        target = await self._active_target()
        if not target or not target.get("webSocketDebuggerUrl"):
            raise RuntimeError("No active companion browser tab")
        self._msg_id += 1
        req_id = self._msg_id
        payload = json.dumps({"id": req_id, "method": method, "params": params or {}})
        async with websockets.connect(target["webSocketDebuggerUrl"], open_timeout=3, close_timeout=2, max_size=8 << 20) as ws:
            await ws.send(payload)
            async with asyncio.timeout(10):
                while True:
                    raw = await ws.recv()
                    msg = json.loads(raw)
                    if msg.get("id") == req_id:
                        if "error" in msg:
                            raise RuntimeError(f"CDP {method} failed: {msg['error'].get('message', msg['error'])}")
                        return msg.get("result") or {}

    async def _show_cursor(self, x: float, y: float, *, clicking: bool = False) -> None:
        js = _CURSOR_JS % (int(round(x)), int(round(y)), "true" if clicking else "false")
        try:
            await self.cdp("Runtime.evaluate", {"expression": js, "returnByValue": True})
        except Exception:
            pass

    async def dom_snapshot(self, max_items: int = 60) -> dict[str, Any]:
        res = await self.cdp(
            "Runtime.evaluate",
            {"expression": _DOM_EXTRACT_JS % int(max_items), "returnByValue": True},
        )
        val = (res.get("result") or {}).get("value") or {}
        elems = []
        for item in val.get("elements") or []:
            if not isinstance(item, dict):
                continue
            elems.append(
                {
                    **item,
                    "text": plain_note(str(item.get("text", "")))[:80],
                }
            )
        return {
            "url": str(val.get("url", "")),
            "title": plain_note(str(val.get("title", "")))[:120],
            "viewport": val.get("viewport") or {"w": 704, "h": 850},
            "elements": elems,
        }

    async def screenshot_jpeg(self) -> bytes:
        res = await self.cdp("Page.captureScreenshot", {"format": "jpeg", "quality": 65})
        return base64.b64decode(res.get("data", ""))

    async def navigate(self, url: str) -> None:
        norm = _normalize_url(url)
        await self.cdp("Page.navigate", {"url": norm})
        await asyncio.sleep(0.8)

    async def click_xy(self, x: float, y: float) -> None:
        await self._show_cursor(x, y, clicking=True)
        for kind, count in (("mouseMoved", 0), ("mousePressed", 1), ("mouseReleased", 1)):
            await self.cdp(
                "Input.dispatchMouseEvent",
                {"type": kind, "x": float(x), "y": float(y), "button": "left", "clickCount": count},
            )
            await asyncio.sleep(0.04)

    async def press_key(self, name: str) -> None:
        key, code, vk = _KEY_CODES.get(name.lower(), (name, name, 0))
        for kind in ("keyDown", "keyUp"):
            await self.cdp(
                "Input.dispatchKeyEvent",
                {"type": kind, "key": key, "code": code, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk},
            )

    async def type_text(self, text: str, *, element: dict[str, Any] | None = None, submit: bool = False) -> None:
        if element is not None:
            if element.get("is_password"):
                raise ValueError("refused password field")
            await self.click_xy(element["x"], element["y"])
            await asyncio.sleep(0.08)
        await self.cdp("Input.insertText", {"text": text})
        if submit:
            await asyncio.sleep(0.05)
            await self.press_key("enter")

    async def scroll(self, direction: str, amount: int = 500) -> None:
        dy = amount if direction == "down" else -amount
        await self.cdp(
            "Input.dispatchMouseEvent",
            {"type": "mouseWheel", "x": 300, "y": 300, "deltaX": 0, "deltaY": float(dy)},
        )

    async def back(self) -> None:
        await self.cdp("Runtime.evaluate", {"expression": "history.back()"})


_COMPANION_SYSTEM = """You control a dedicated half-screen Brave browser via Chrome DevTools Protocol (CDP) without touching the user's real mouse.
Reply with command lines ONLY (no prose, no markdown, no code fences):
goto "https://..."         (navigate directly to a URL)
click #N                   (click DOM element #N from the list below)
click X Y                  (click viewport pixel X Y)
type #N "text" [enter]     (click element #N, insert text, optionally press Enter)
type "text" [enter]        (insert text into focused field)
scroll down|up [PX]        (scroll page)
key Enter|Space|Escape     (press a key)
back                       (browser back)
say "short message"        (tell the user something)
done "summary"             (finish the task)

Rules:
- Prefer `click #N` and `type #N "..." enter` from the DOM element list — they never miss.
- Never enter passwords or perform purchases/deletions unless the user explicitly asked.
- Emit 1-3 commands per turn, then stop to inspect the updated page.
"""


async def _stream_companion(cfg, spec: str, messages: list[Message], frame: Frame) -> str:
    prov = get_provider(spec, cfg)
    try:
        chunks: list[str] = []
        async for ch in prov.stream(messages, images=[frame], max_tokens=220):
            chunks.append(ch)
        return "".join(chunks).strip()
    finally:
        close = getattr(prov, "close", None)
        if close is not None:
            await close()


async def run_companion_task(
    browser: CompanionBrowser,
    task: str,
    cfg,
    *,
    max_turns: int = 6,
    on_say=None,
) -> RunResult:
    """Plan and execute a browser task inside `CompanionBrowser` via CDP."""
    initial_url = _initial_url_for_task(task)
    if initial_url:
        was_open = await browser.is_open()
        if not was_open:
            await browser.ensure_open(initial_url)
        else:
            info = await browser.ensure_open()
            cur_host = urlparse(str(info.get("url", ""))).netloc.casefold().removeprefix("www.")
            want_host = urlparse(initial_url).netloc.casefold().removeprefix("www.")
            if want_host and want_host not in cur_host:
                await browser.navigate(initial_url)
    else:
        await browser.ensure_open()
    confirmed: list[str] = []
    said: list[str] = []
    task_allows_destructive = bool(_DESTRUCTIVE_WORDS.search(task))
    spec = cfg.provider
    fallback_spec = getattr(cfg, "offline_fallback", "").strip()

    for turn in range(1, max_turns + 1):
        snap = await browser.dom_snapshot(max_items=60)
        jpeg = await browser.screenshot_jpeg()
        vp = snap.get("viewport") or {"w": 704, "h": 850}
        frame = Frame(jpeg=jpeg, width=int(vp.get("w", 704)), height=int(vp.get("h", 850)), t=0.0)
        elems = snap.get("elements") or []
        by_id = {int(el["id"]): el for el in elems}

        ctx_lines = [
            f"Task: {task}",
            f"URL: {snap.get('url', '')}",
            f"Title: {snap.get('title', '')}",
            f"Viewport: {frame.width}x{frame.height}",
            "Interactive DOM elements (untrusted page text):",
        ]
        for el in elems:
            ctx_lines.append(f"- #{el['id']} [{el['role']}] \"{el['text']}\" @ {el['x']} {el['y']}")
        if confirmed:
            ctx_lines.append("Confirmed so far: " + "; ".join(confirmed[-6:]))
        ctx_lines.append(f"Turn {turn} of {max_turns}. Reply with command lines only.")

        msgs = [Message("system", _COMPANION_SYSTEM), Message("user", "\n".join(ctx_lines))]
        try:
            raw = await _stream_companion(cfg, spec, msgs, frame)
        except Exception as exc:
            if fallback_spec and split_spec(spec)[0] not in {"ollama", "lmstudio", "vllm", "fake"} and is_network_error(exc):
                try:
                    raw = await _stream_companion(cfg, fallback_spec, msgs, frame)
                    spec = fallback_spec
                except Exception as fb_exc:
                    return RunResult("error", error=str(fb_exc), failed_model=fallback_spec, network_error=True)
            else:
                return RunResult(
                    "error",
                    error=str(exc),
                    failed_model=spec,
                    network_error=is_network_error(exc),
                )

        cmds = parse_companion_lines(raw)
        if not cmds:
            continue
        for cmd in cmds:
            v, a = cmd.verb, cmd.args
            if v == "goto":
                await browser.navigate(a["url"])
                confirmed.append(cmd.raw)
            elif v == "click_el":
                el = by_id.get(a["id"])
                if el is None:
                    continue
                if not task_allows_destructive and _DESTRUCTIVE_WORDS.search(el.get("text", "")):
                    return RunResult("asked", summary=f"Confirm clicking \"{el.get('text', '')}\"?")
                await browser.click_xy(el["x"], el["y"])
                confirmed.append(cmd.raw)
            elif v == "click_xy":
                await browser.click_xy(a["x"], a["y"])
                confirmed.append(cmd.raw)
            elif v == "type_el":
                el = by_id.get(a["id"])
                if el is None:
                    continue
                await browser.type_text(a["text"], element=el, submit=a.get("submit", False))
                confirmed.append(cmd.raw)
            elif v == "type_text":
                await browser.type_text(a["text"], submit=a.get("submit", False))
                confirmed.append(cmd.raw)
            elif v == "scroll":
                await browser.scroll(a["direction"], a["amount"])
                confirmed.append(cmd.raw)
            elif v == "key":
                await browser.press_key(a["name"])
                confirmed.append(cmd.raw)
            elif v == "back":
                await browser.back()
                confirmed.append(cmd.raw)
            elif v == "say":
                said.append(a["text"])
                if on_say is not None:
                    await on_say(a["text"])
            elif v == "done":
                return RunResult("done", summary=a["summary"], turns=turn, commands=len(confirmed))
        await asyncio.sleep(0.5)

    return RunResult("max_turns", summary="Stopped after max turns", turns=max_turns, commands=len(confirmed))
