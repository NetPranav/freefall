"""Tests for first-class NVIDIA NIM provider support."""

from __future__ import annotations

from freefall.config import Config
from freefall.providers import get_provider


def test_nvidia_and_nim_provider_resolution(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-12345")
    cfg = Config()

    p1 = get_provider("nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b", cfg)
    assert p1.vendor == "nvidia"
    assert p1.base_url == "https://integrate.api.nvidia.com/v1"
    assert p1.headers()["authorization"] == "Bearer nvapi-test-12345"

    p2 = get_provider("nim:nvidia/nemotron-3.5-super-vl-120b-a12b", cfg)
    assert p2.vendor == "nvidia"
    assert p2.base_url == "https://integrate.api.nvidia.com/v1"
    assert p2.headers()["authorization"] == "Bearer nvapi-test-12345"
