"""Tests for instant macOS window/app commands and spoken polite prefixes."""

from __future__ import annotations

from freefall import instant


def test_minimize_and_hide_on_macos():
    for phrase in (
        "minimize",
        "minimize it",
        "minimize this window",
        "minimize this application",
        "Hey, I want you to minimize this application",
        "could you please minimize the window",
    ):
        intent = instant.match(phrase, platform="macos")
        assert intent is not None, phrase
        assert intent.kind == "press"
        assert intent.keys == ("cmd", "m")

    for phrase in ("hide", "hide this app", "hide this application"):
        intent = instant.match(phrase, platform="macos")
        assert intent is not None, phrase
        assert intent.kind == "press"
        assert intent.keys == ("cmd", "h")

    # Non-macOS does not emit cmd+m / cmd+h
    assert instant.match("minimize this application", platform="windows") is None


def test_switch_back_and_reopen_last_app():
    sw = instant.match("switch back", platform="macos")
    assert sw is not None and sw.kind == "press" and sw.keys == ("cmd", "tab")

    sw_win = instant.match("switch back", platform="windows")
    assert sw_win is not None and sw_win.kind == "press" and sw_win.keys == ("alt", "tab")

    for phrase in ("reopen it", "bring it back", "unminimize", "open it again"):
        assert instant.match(phrase, platform="macos", last_app=None) is None
        reopened = instant.match(phrase, platform="macos", last_app="Ghostty")
        assert reopened is not None, phrase
        assert reopened.kind == "open"
        assert reopened.text == "Ghostty"


def test_destructive_close_and_quit_are_not_instant():
    assert instant.match("close this window", platform="macos") is None
    assert instant.match("quit this app", platform="macos") is None
