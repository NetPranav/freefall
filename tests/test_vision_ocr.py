"""Tests for native macOS Vision OCR text grounding."""

from __future__ import annotations

import asyncio
import io
import sys

import pytest
from PIL import Image, ImageDraw

from freefall.brain.prompt import build_context, system_prompt
from freefall.commands import NORM1000, PIXELS
from freefall.ocr import OCRItem, available, extract_ocr, extract_ocr_async, format_ocr_lines
from freefall.types import Frame


def test_format_ocr_lines_pixels_and_norm1000():
    items = [OCRItem(text='Click "Subscribe"', cx=0.5, cy=0.25, w=0.1, h=0.05)]
    px_lines = format_ocr_lines(items, 1280, 800, PIXELS)
    assert px_lines == ['- "Click \\"Subscribe\\"" @ 640 200']

    grid_lines = format_ocr_lines(items, 1280, 800, NORM1000)
    assert grid_lines == ['- "Click \\"Subscribe\\"" @ 500 250']


def test_prompt_and_context_include_ocr():
    sp = system_prompt(NORM1000, platform="macos", ocr=True)
    assert "Visible screen text coordinates (from macOS Vision OCR)" in sp

    sp_guide = system_prompt(NORM1000, platform="macos", guide=True, ocr=True)
    assert "Visible screen text coordinates" not in sp_guide

    ctx = build_context(
        task="Play first video",
        frame=Frame(jpeg=b"x", width=1280, height=800, t=0.0),
        turn=1,
        max_turns=6,
        held="none",
        confirmed=[],
        feedback=[],
        space=NORM1000,
        ocr_lines=['- "First Video" @ 250 400'],
    )
    assert "Visible screen text (macOS Vision OCR" in ctx
    assert '@ = exact center in 0-1000 grid' in ctx
    assert '- "First Video" @ 250 400' in ctx


@pytest.mark.skipif(sys.platform != "darwin" or not available(), reason="requires macOS Vision framework")
def test_extract_ocr_on_rendered_screenshot_and_invalid_bytes():
    assert extract_ocr(b"not-a-jpeg") == []

    img = Image.new("RGB", (1280, 800), (25, 25, 30))
    d = ImageDraw.Draw(img)
    d.rectangle([100, 120, 420, 200], fill=(220, 40, 40))
    d.text((130, 150), "Subscribe Now", fill=(255, 255, 255))
    d.rectangle([600, 500, 1050, 580], fill=(50, 50, 60))
    d.text((630, 530), "First YouTube Video Title", fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    jpeg = buf.getvalue()

    items = asyncio.run(extract_ocr_async(jpeg))
    assert items
    yt = [it for it in items if "YouTube" in it.text or "Video" in it.text]
    assert yt, f"expected YouTube video title in {items}"
    cx_px = round(yt[0].cx * 1280)
    cy_px = round(yt[0].cy * 800)
    assert abs(cx_px - 690) < 60
    assert abs(cy_px - 535) < 40
