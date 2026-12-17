"""On-device wake word detection: transcript prefix gate + optional ONNX KWS model."""

from __future__ import annotations

import array
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_WAKE_WORD = "hey"
_PUNCT_AFTER_WAKE = ",:;.!?"
_STRIP_EDGE_PUNCT = " \t.,;:!?-–—\"'“”()"
_LEADING_FILLER = re.compile(r"^(?:uh|um|oh|ok|okay|yo)(?:[\s,:;.!?]+|$)", re.I)


class WakeWordError(RuntimeError):
    """Raised when an ONNX wake word model cannot be loaded or executed."""


@dataclass(frozen=True)
class WakeResult:
    matched: bool
    wake_only: bool
    command: str
    score: float = 1.0


def _norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split()).casefold()


@dataclass
class WakeWordGate:
    phrase: str = DEFAULT_WAKE_WORD
    window_s: float = 6.0
    awake_until: float = 0.0

    def is_awake(self, now: float) -> bool:
        return bool(self.awake_until > 0.0 and now <= self.awake_until)

    def trigger(self, now: float) -> None:
        self.awake_until = now + max(0.5, float(self.window_s))

    def check_transcript(self, text: str, now: float, *, peek: bool = False) -> WakeResult:
        """Check if `text` starts with the wake phrase or arrives inside the awake window."""
        cleaned = " ".join(unicodedata.normalize("NFC", text).split())
        if not cleaned:
            return WakeResult(False, False, "")
        target = _norm(self.phrase)
        if not target:
            return WakeResult(True, False, cleaned)

        candidate = cleaned.lstrip(_STRIP_EDGE_PUNCT)
        candidate_no_filler = _LEADING_FILLER.sub("", candidate, count=1).lstrip(_STRIP_EDGE_PUNCT)
        accepted = (target, "hay") if target == "hey" else (target,)

        for probe in (candidate, candidate_no_filler):
            if not probe:
                continue
            low = probe.casefold()
            for prefix in accepted:
                if low == prefix or (
                    low.startswith(prefix)
                    and (
                        len(low) == len(prefix)
                        or low[len(prefix)].isspace()
                        or low[len(prefix)] in _PUNCT_AFTER_WAKE
                    )
                ):
                    rest = probe[len(prefix) :].lstrip(" \t" + _PUNCT_AFTER_WAKE).strip()
                    if not peek:
                        self.trigger(now)
                    if not rest:
                        return WakeResult(True, True, "")
                    return WakeResult(True, False, rest)

        if self.is_awake(now):
            if not peek:
                self.awake_until = 0.0
            return WakeResult(True, False, cleaned)
        return WakeResult(False, False, "")


@dataclass
class OnnxWakeModel:
    """CPU-only ONNX Runtime wrapper for user-supplied keyword spotting models."""

    model_path: Path
    threshold: float = 0.5
    frame_samples: int = 1280
    cooldown_s: float = 1.5
    session: Any = None
    _buf: bytearray = field(default_factory=bytearray, init=False, repr=False)
    _last_hit: float = field(default=-1e9, init=False, repr=False)
    _input_name: str = field(default="", init=False, repr=False)

    def __post_init__(self) -> None:
        self.model_path = Path(self.model_path).expanduser()
        if self.session is None:
            if not self.model_path.is_file() or self.model_path.suffix.lower() != ".onnx":
                raise WakeWordError(f"wake model not found or not an .onnx file: {self.model_path}")
            try:
                import onnxruntime as ort
            except ImportError as exc:
                raise WakeWordError("onnxruntime is required for ONNX wake word models (install local-stt)") from exc
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            opts.inter_op_num_threads = 1
            self.session = ort.InferenceSession(str(self.model_path), opts, providers=["CPUExecutionProvider"])
        inputs = self.session.get_inputs()
        self._input_name = inputs[0].name if inputs else "input"

    def feed(self, pcm: bytes, now: float) -> float:
        """Feed PCM16 mono bytes and return the max confidence score across complete frames."""
        if not pcm:
            return 0.0
        self._buf.extend(pcm)
        frame_bytes = self.frame_samples * 2
        best = 0.0
        while len(self._buf) >= frame_bytes:
            chunk = bytes(self._buf[:frame_bytes])
            del self._buf[:frame_bytes]
            samples = array.array("h")
            samples.frombytes(chunk)
            try:
                import numpy as np

                arr = (np.asarray(samples, dtype=np.float32) / 32768.0).reshape(1, self.frame_samples)
            except ImportError:
                arr = [[s / 32768.0 for s in samples]]
            out = self.session.run(None, {self._input_name: arr})
            raw_val = out[0]
            while hasattr(raw_val, "__len__") and not isinstance(raw_val, (str, bytes)):
                raw_val = raw_val[0]
            score = float(raw_val)
            if score > best:
                best = score
        if best >= self.threshold and now - self._last_hit >= self.cooldown_s:
            self._last_hit = now
            return best
        if best >= self.threshold:
            return 0.0
        return best

    def triggered(self, pcm: bytes, now: float) -> bool:
        return self.feed(pcm, now) >= self.threshold
