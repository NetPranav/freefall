"""Native macOS Vision OCR text grounding (`VNRecognizeTextRequest`).

Extracts visible text labels and their exact normalized bounding-box centers
from screenshot JPEGs in-process via Apple's Vision framework, so small/free
vision models can click exact @ X Y coordinates instead of guessing pixels.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class OCRItem:
    text: str
    cx: float  # 0..1 from left
    cy: float  # 0..1 from top
    w: float
    h: float


@lru_cache(maxsize=1)
def available() -> bool:
    """True when running on macOS with Vision.framework + PyObjC available."""
    if sys.platform != "darwin":
        return False
    try:
        import Foundation
        import objc

        bundle = Foundation.NSBundle.bundleWithPath_("/System/Library/Frameworks/Vision.framework")
        if not bundle or not bundle.load():
            return False
        objc.lookUpClass("VNRecognizeTextRequest")
        objc.lookUpClass("VNImageRequestHandler")
        return True
    except Exception:
        return False


def extract_ocr(jpeg: bytes, *, max_items: int = 80, accurate: bool = True) -> list[OCRItem]:
    """Run Apple Vision text recognition on `jpeg` bytes (synchronous)."""
    if not jpeg or not available():
        return []
    import Foundation
    import objc

    from .brain.prompt import plain_note

    VNRecognizeTextRequest = objc.lookUpClass("VNRecognizeTextRequest")
    VNImageRequestHandler = objc.lookUpClass("VNImageRequestHandler")

    items: list[OCRItem] = []
    with objc.autorelease_pool():
        data = Foundation.NSData.dataWithBytes_length_(jpeg, len(jpeg))
        if data is None:
            return []
        req = VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(0 if accurate else 1)
        req.setUsesLanguageCorrection_(True)
        handler = VNImageRequestHandler.alloc().initWithData_options_(data, {})
        ok = handler.performRequests_error_([req], None)
        if isinstance(ok, tuple):
            ok = ok[0]
        if not ok:
            return []
        for obs in req.results() or []:
            cands = obs.topCandidates_(1)
            if not cands:
                continue
            raw = str(cands[0].string() or "")
            cleaned = plain_note(raw)[:80].strip()
            if not cleaned or (len(cleaned) == 1 and not cleaned.isalnum()):
                continue
            box = obs.boundingBox()
            cx = min(1.0, max(0.0, float(box.origin.x + box.size.width / 2.0)))
            cy = min(1.0, max(0.0, float(1.0 - (box.origin.y + box.size.height / 2.0))))
            w = min(1.0, max(0.0, float(box.size.width)))
            h = min(1.0, max(0.0, float(box.size.height)))
            items.append(OCRItem(text=cleaned, cx=cx, cy=cy, w=w, h=h))

    items.sort(key=lambda it: (round(it.cy * 40), it.cx))
    return items[:max_items]


def format_ocr_lines(items: list[OCRItem], width: int, height: int, space: str) -> list[str]:
    """Format OCR items as `- "<text>" @ X Y` in `norm1000` or pixel space."""
    grid = space == "norm1000"
    w = max(1, int(width))
    h = max(1, int(height))
    out: list[str] = []
    for it in items:
        x = round(it.cx * 1000) if grid else round(it.cx * w)
        y = round(it.cy * 1000) if grid else round(it.cy * h)
        escaped = it.text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
        out.append(f'- "{escaped}" @ {x} {y}')
    return out


async def extract_ocr_async(
    jpeg: bytes,
    *,
    max_items: int = 80,
    accurate: bool = True,
    timeout_s: float = 1.5,
) -> list[OCRItem]:
    """Run Vision OCR off the event loop with a hard timeout."""
    if not jpeg or not available():
        return []
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(extract_ocr, jpeg, max_items=max_items, accurate=accurate),
            timeout=timeout_s,
        )
    except Exception:
        return []
