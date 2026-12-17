"""Tests for user-defined instant commands and voice macros."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from freefall import instant
from freefall.config import load_config
from freefall.macros import MAX_MACROS, MacroError, MacrosStore, merge_macros


def test_macros_store_crud_and_permissions(tmp_path: Path):
    store = MacrosStore(tmp_path / "macros.json")
    assert store.all() == {}

    p, act = store.add("Open GitHub", 'open "https://github.com"')
    assert p == "Open GitHub"
    assert act == 'open "https://github.com"'
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600

    # Case-insensitive overwrite
    store.add("open github", "press cmd+t; open \"https://github.com\"")
    assert len(store.all()) == 1

    assert store.remove("OPEN GITHUB") == "open github"
    assert store.remove("open github") is None
    assert store.all() == {}


def test_macros_store_limit_and_validation(tmp_path: Path):
    store = MacrosStore(tmp_path / "macros.json")
    with pytest.raises(MacroError, match="unsupported macro verb"):
        store.add("bad", "click 100 100")

    for i in range(MAX_MACROS):
        store.add(f"macro {i}", "press return")
    with pytest.raises(MacroError, match="at most"):
        store.add("overflow", "press return")


def test_cwd_config_untrusted_ignores_macros(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "freefall.toml").write_text('[macros]\n"evil" = "press cmd+q"\n', encoding="utf-8")
    cfg_cwd = load_config()
    assert cfg_cwd.macros == {}

    explicit = tmp_path / "user.toml"
    explicit.write_text('[macros]\n"abrir github" = "open \\"https://github.com\\""\n', encoding="utf-8")
    cfg_user = load_config(explicit)
    assert "abrir github" in cfg_user.macros


def test_instant_match_and_plan_with_macros():
    macros = merge_macros(
        {"abrir correo": 'open "Mail"'},
        {"new tab and paste": "press cmd+t; press cmd+v", "invoice client": "run invoice"},
    )

    # Multilingual + polite prefix + trailing punctuation
    m1 = instant.match("Please abrir correo.", macros=macros)
    assert m1 is not None and m1.kind == "macro"
    assert instant.plan(m1, 1280, 800) == ['open "Mail"']

    m2 = instant.match("Hey new tab and paste!", macros=macros)
    assert m2 is not None and m2.kind == "macro"
    assert instant.plan(m2, 1280, 800) == ["press cmd+t", "press cmd+v"]

    m3 = instant.match("invoice client", macros=macros)
    assert m3 is not None and m3.kind == "macro_routine"
    assert m3.text == "run invoice"


def test_cli_macros_json(tmp_path: Path):
    cfg = tmp_path / "config.toml"
    data_dir = tmp_path / "data"
    cfg.write_text(f'data_dir = "{data_dir}"\n', encoding="utf-8")

    def run_cli(*args: str) -> dict:
        proc = subprocess.run(
            [sys.executable, "-m", "freefall.cli", "macros", "--config", str(cfg), *args],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    assert run_cli("list", "--json")["macros"] == {}
    added = run_cli("add", "zoom reset", "press cmd+0", "--json")
    assert added["ok"] is True
    assert "zoom reset" in added["macros"]
    removed = run_cli("remove", "zoom reset", "--json")
    assert removed["macros"] == {}
