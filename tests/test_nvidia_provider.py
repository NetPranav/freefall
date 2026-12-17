"""Tests for first-class NVIDIA NIM provider support."""

from __future__ import annotations

from freefall.commands import LineParser, NORM1000, model_space
from freefall.config import Config
from freefall.providers import get_provider
from freefall.providers.base import Message


def test_nvidia_and_nim_provider_resolution(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-12345")
    cfg = Config()

    p1 = get_provider("nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b", cfg)
    assert p1.vendor == "nvidia"
    assert p1.base_url == "https://integrate.api.nvidia.com/v1"
    assert p1.headers()["authorization"] == "Bearer nvapi-test-12345"
    assert model_space("nvidia/nemotron-3.5-super-vl-120b-a12b") == NORM1000
    assert p1.coordinate_space == NORM1000
    assert p1.payload([Message("user", "hi")], [], 100)["chat_template_kwargs"] == {"enable_thinking": False}

    cmds = LineParser(width=1280, height=800, space=p1.coordinate_space).feed("click 750 750\n")
    assert len(cmds) == 1
    assert cmds[0].verb == "click"
    assert cmds[0].args["x"] == 960 and cmds[0].args["y"] == 600

    p2 = get_provider("nim:nvidia/nemotron-3.5-super-vl-120b-a12b", cfg)
    assert p2.vendor == "nvidia"
    assert p2.base_url == "https://integrate.api.nvidia.com/v1"
    assert p2.headers()["authorization"] == "Bearer nvapi-test-12345"
