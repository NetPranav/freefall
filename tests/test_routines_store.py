"""Tests for persistent RoutinesStore, parameterized routine steps, matching, and CLI."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from freefall.elements import ElementTable
from freefall.routines_store import MAX_ROUTINES, RoutineStoreError, RoutinesStore
from freefall.server.routines import match, match_with_params
from freefall.tasks.routines import Routine, Step


def _sample_plan(param: str | None = None) -> dict:
    if param:
        return {
            "request": "invoice client",
            "target": "Billing",
            "steps": [
                {"action": "type", "role": "AXTextField", "label": "Client", "param": param},
                {"action": "press", "role": "AXButton", "label": "Create"},
            ],
        }
    return {
        "request": "search for Jev",
        "target": "Directory",
        "steps": [
            {"action": "type", "role": "AXSearchField", "label": "Search", "word": 3},
            {"action": "press", "role": "AXButton", "label": "Go"},
        ],
    }


def test_store_crud_and_permissions(tmp_path: Path):
    store = RoutinesStore(tmp_path / "routines.json")
    assert store.list() == []

    saved = store.save("Search Jev", _sample_plan())
    assert saved["name"] == "Search Jev"
    assert len(store.list()) == 1

    mode = stat.S_IMODE(store.path.stat().st_mode)
    assert mode == 0o600

    # Case-insensitive + whitespace-normalized update
    store.save("  search   jev ", _sample_plan("client"))
    rows = store.list()
    assert len(rows) == 1
    assert rows[0]["plan"]["steps"][0]["param"] == "client"

    assert store.get("search jev") is not None
    assert store.remove("SEARCH JEV") is True
    assert store.remove("SEARCH JEV") is False
    assert store.list() == []


def test_store_limit_and_validation(tmp_path: Path):
    store = RoutinesStore(tmp_path / "routines.json")
    for i in range(MAX_ROUTINES):
        store.save(f"r{i}", _sample_plan())
    with pytest.raises(RoutineStoreError, match="at most"):
        store.save("overflow", _sample_plan())

    with pytest.raises(RoutineStoreError):
        store.save("bad", {"request": "hi", "target": "App", "steps": []})


def test_parameterized_step_resolve_and_safety():
    plan = _sample_plan("client")
    routine = Routine.read(plan)
    table = ElementTable(
        table="",
        frame_seq=1,
        width=800,
        height=600,
        elements={
            1: {"id": 1, "role": "AXTextField", "title": "Client", "enabled": True},
            2: {"id": 2, "role": "AXButton", "title": "Create", "enabled": True},
        },
    )
    cmd = routine.steps[0].resolve(table, routine.request, params={"client": "Acme Corp"})
    assert cmd is not None
    assert cmd.verb == "el_type"
    assert cmd.args["text"] == "Acme Corp"

    # Missing param or secret-like param returns None (hands off to planner)
    assert routine.steps[0].resolve(table, routine.request, params={}) is None
    assert routine.steps[0].resolve(table, routine.request, params={"client": "sk-1234567890abcdef1234567890"}) is None

    # Password field is refused at both read() and resolve()
    with pytest.raises(ValueError, match="safe text field"):
        Step.read({"action": "type", "role": "AXTextField", "label": "Password", "param": "pw"}, "login")


def test_match_with_params():
    r_plain = Routine.read(_sample_plan())
    r_param = Routine.read(_sample_plan("client"))
    catalog = {"search jev": r_plain, "invoice": r_param}

    assert match(catalog, "run search jev.") == r_plain
    assert match_with_params(catalog, "run invoice client=Acme") == (r_param, {"client": "Acme"})
    assert match_with_params(catalog, 'run invoice client="Acme Corp"') == (r_param, {"client": "Acme Corp"})
    assert match_with_params(catalog, "run invoice for Acme.") == (r_param, {"client": "Acme"})
    assert match_with_params(catalog, "run invoice Acme") == (r_param, {"client": "Acme"})


def test_cli_routines_json(tmp_path: Path):
    cfg = tmp_path / "config.toml"
    data_dir = tmp_path / "data"
    cfg.write_text(f'data_dir = "{data_dir}"\n', encoding="utf-8")
    steps = json.dumps(_sample_plan("client")["steps"])

    def run_cli(*args: str) -> dict:
        proc = subprocess.run(
            [sys.executable, "-m", "freefall.cli", "routines", "--config", str(cfg), "--json", *args],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    assert run_cli("list")["routines"] == []
    added = run_cli("add", "invoice", "--target", "Billing", "--request", "invoice client", "--steps", steps)
    assert added["ok"] is True
    assert len(added["routines"]) == 1

    shown = run_cli("show", "invoice")
    assert shown["name"] == "invoice"

    removed = run_cli("remove", "invoice")
    assert removed["routines"] == []
