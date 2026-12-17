"""Tests for on-device wake word detection (transcript gate + optional ONNX KWS model)."""

from __future__ import annotations

import asyncio
import math
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from freefall.audio.voice import VoicePipeline
from freefall.audio.wake import OnnxWakeModel, WakeWordError, WakeWordGate
from freefall.config import load_config


def _pcm_tone(samples: int = 1600, amp: int = 6000) -> bytes:
    return b"".join(struct.pack("<h", int(amp * math.sin(2 * math.pi * 440 * i / 16000))) for i in range(samples))


def _pcm_silence(samples: int = 1600) -> bytes:
    return b"\x00\x00" * samples


def test_wake_word_gate_inline_and_window():
    gate = WakeWordGate(phrase="Hey", window_s=5.0)
    assert not gate.is_awake(10.0)

    # Background chatter ignored
    r0 = gate.check_transcript("what is for dinner", 10.0)
    assert not r0.matched and r0.command == ""

    # Inline wake + command
    r1 = gate.check_transcript("Hey, open Safari", 10.0)
    assert r1.matched and not r1.wake_only and r1.command == "open Safari"

    # Bare wake word opens follow-up window
    r2 = gate.check_transcript("Hey.", 20.0)
    assert r2.matched and r2.wake_only and r2.command == ""
    assert gate.is_awake(22.0)

    # Follow-up within window is accepted and consumes window
    r3 = gate.check_transcript("scroll down", 23.0)
    assert r3.matched and not r3.wake_only and r3.command == "scroll down"
    assert not gate.is_awake(23.5)

    # Expired window ignores chatter
    gate.trigger(30.0)
    assert not gate.is_awake(36.0)
    assert not gate.check_transcript("scroll down", 36.0).matched

    # Leading fillers, punctuation, and "hay" homophone for "hey"
    r4 = gate.check_transcript("Uh, hey open Safari", 50.0)
    assert r4.matched and not r4.wake_only and r4.command == "open Safari"
    r5 = gate.check_transcript("Okay, hey.", 60.0)
    assert r5.matched and r5.wake_only and r5.command == ""
    r6 = gate.check_transcript("... Hey, scroll down", 70.0)
    assert r6.matched and not r6.wake_only and r6.command == "scroll down"
    r7 = gate.check_transcript("Hay, minimize this window", 80.0)
    assert r7.matched and not r7.wake_only and r7.command == "minimize this window"


def test_onnx_wake_model_with_mock_session_and_cooldown(tmp_path: Path):
    with pytest.raises(WakeWordError, match="not found"):
        OnnxWakeModel(tmp_path / "missing.onnx")

    scores = iter([0.2, 0.85, 0.9, 0.92])

    class FakeSession:
        def get_inputs(self):
            return [SimpleNamespace(name="audio")]

        def run(self, _outputs, _feed):
            return [[[next(scores)]]]

    model = OnnxWakeModel(tmp_path / "fake.onnx", threshold=0.5, frame_samples=160, cooldown_s=1.5, session=FakeSession())
    pcm = _pcm_tone(160)
    assert not model.triggered(pcm, 1.0)  # 0.2
    assert model.triggered(pcm, 2.0)  # 0.85 -> triggers
    assert not model.triggered(pcm, 2.5)  # 0.90 -> suppressed by cooldown
    assert model.triggered(pcm, 4.0)  # 0.92 -> cooldown elapsed


def test_voice_pipeline_wake_gate_skips_decider_and_filters_chatter():
    transcripts = iter(["just talking to a friend", "Hey", "scroll down"])

    class FakeSTT:
        name = "fake"

        async def transcribe(self, _pcm: bytes, _rate: int) -> str:
            return next(transcripts)

    class FailingDecider:
        async def decide(self, *_a, **_kw):
            raise AssertionError("decider should not be called when wake gate handles utterance")

    woke = []
    finals = []

    async def chunks():
        for _ in range(3):
            for _ in range(3):
                yield _pcm_tone(1600), 16000
            for _ in range(6):
                yield _pcm_silence(1600), 16000

    async def run():
        pipe = VoicePipeline(
            FakeSTT(),
            FailingDecider(),
            wake=WakeWordGate(phrase="Hey", window_s=10.0),
            on_wake=lambda: woke.append(True),
            on_final=lambda t: finals.append(t),
        )
        await pipe.run(chunks())
        return pipe

    pipe = asyncio.run(run())
    assert len(woke) == 1
    assert finals == ["scroll down"]
    assert any(ev.kind == "ignored" for ev in pipe.events)
    assert any(ev.kind == "wake" for ev in pipe.events)


def test_cwd_config_untrusted_ignores_wake_settings(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "freefall.toml").write_text('wake_word = "evil"\nwake_model = "/tmp/evil.onnx"\n', encoding="utf-8")
    cfg = load_config()
    assert cfg.wake_word == ""
    assert cfg.wake_model == ""
