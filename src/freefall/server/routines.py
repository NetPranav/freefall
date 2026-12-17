"""Session-only routine lookup and gated replay. The client owns its local files."""

from __future__ import annotations

import shlex

from ..brain.loop import RunResult
from ..clock import ActionTiming
from ..tasks.routines import Routine
from .dispatch import recoverable


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


def catalog(data: dict) -> dict[str, Routine]:
    rows = data.get("routines")
    if not isinstance(rows, list) or len(rows) > 32:
        raise ValueError("invalid routine list")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"name", "plan"}:
            raise ValueError("invalid named routine")
        name = row["name"]
        if not isinstance(name, str) or len(name) > 80 or not name.isprintable() or not _key(name):
            raise ValueError("invalid routine name")
        key = _key(name)
        if key in result:
            raise ValueError("duplicate routine name")
        result[key] = Routine.read(row["plan"])
    return result


def _routine_params(routine: Routine) -> list[str]:
    seen: list[str] = []
    for step in routine.steps:
        if step.param and step.param not in seen:
            seen.append(step.param)
    return seen


def _parse_params(routine: Routine, rest: str) -> dict[str, str]:
    rest = rest.strip()
    if not rest:
        return {}
    try:
        tokens = shlex.split(rest)
    except ValueError:
        tokens = rest.split()
    params: dict[str, str] = {}
    if tokens and all("=" in tok and tok.split("=", 1)[0].isidentifier() for tok in tokens):
        for tok in tokens:
            k, v = tok.split("=", 1)
            params[k] = v
        return params
    names = _routine_params(routine)
    if len(names) == 1:
        cleaned = rest
        if cleaned.lower().startswith("for "):
            cleaned = cleaned[4:].strip()
        if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
            cleaned = cleaned[1:-1]
        if cleaned:
            params[names[0]] = cleaned
    return params


def match(routines: dict[str, Routine], text: str, *, exact: bool = False) -> Routine | None:
    matched = match_with_params(routines, text, exact=exact)
    return matched[0] if matched else None


def match_with_params(
    routines: dict[str, Routine], text: str, *, exact: bool = False
) -> tuple[Routine, dict[str, str]] | None:
    verb, _, rest = " ".join(text.split()).partition(" ")
    if verb.casefold() != "run" or not rest:
        return None
    name = rest.casefold()
    # Speech transcription often adds a final period. Prefer the exact name.
    if exact or name in routines:
        r = routines.get(name)
        return (r, {}) if r else None
    stripped = name.removesuffix(".")
    if stripped in routines:
        return routines[stripped], {}
    if exact:
        return None
    # Match longest routine name prefix followed by parameters.
    best_name = None
    for candidate_name in sorted(routines, key=len, reverse=True):
        if name.startswith(candidate_name + " "):
            best_name = candidate_name
            break
    if best_name is None:
        return None
    routine = routines[best_name]
    arg_str = rest[len(best_name) :].strip()
    if arg_str.endswith(".") and "=" not in arg_str:
        arg_str = arg_str[:-1].strip()
    return routine, _parse_params(routine, arg_str)


async def replay(brain, routine: Routine, params: dict[str, str] | None = None) -> RunResult | None:
    """None means the planner can take over. Never retry a possibly posted action.
    A replay posts input like a run, so it holds the acting lock (safety/acting.py)."""
    with brain.acting():
        return await _replay(brain, routine, params=params)


async def _replay(brain, routine: Routine, params: dict[str, str] | None = None) -> RunResult | None:
    session = brain.executor.s
    brain.task = routine.request
    if not await brain.ring.wait_first():
        return RunResult("error", error="No screen frame for this routine")
    for index, step in enumerate(routine.steps, 1):
        if session.guard_tripped() or session.stopping or brain.killswitch.stopped or brain.interrupted.is_set():
            return RunResult("stopped")
        # Frames held by the app: the newest is from before the hold, so no
        # step resolves on it. Wait for a newer one, or stop and name the cause.
        if (why := await brain._wait_frames()) is not None:
            return RunResult("error", error=f"the app stopped sending the screen: {why}")
        if session.guard_tripped() or session.stopping or brain.killswitch.stopped:
            return RunResult("stopped")
        frame = brain.ring.newest()
        if not frame or not brain.elements or step.action == "plan":
            return None
        table = await brain.elements.wait_for(frame.seq, frame.width, frame.height)
        if session.guard_tripped() or session.stopping:
            return RunResult("stopped")
        frame = brain.ring.newest()
        if not table or not frame or table.frame_seq != frame.seq or not table.fits(frame.width, frame.height):
            return None
        cmd = step.resolve(table, routine.request, params=params)
        if cmd is None:
            return None
        brain.table = table
        now = brain.clock.now()
        timing = ActionTiming(1, index, cmd.raw, frame.t, now, now, now, now)
        await brain._dispatch(cmd, timing, frame)
        error = timing.extra.get("error")
        if brain.killswitch.stopped or timing.extra.get("verdict") not in ("allow", "confirm"):
            return RunResult("stopped", "routine action refused")
        if error:
            # The ordinary dispatcher waits for a newer frame on stale_target.
            # Only explicit, unposted refusals can hand off to the planner.
            if error == "stale_target" or recoverable(error, session.mode):
                return None
            return RunResult("stopped", "routine action failed")
        if index < len(routine.steps) and not brain.cfg.dry_run:
            # A changed or unchanged table must correspond to a subsequent frame.
            if not await brain.ring.wait_for(lambda f, seq=frame.seq: f.seq > seq, brain.cfg.app_response_timeout_s):
                return None
    result = RunResult("done", "Routine finished", commands=len(routine.steps), timings=brain.timings)
    brain._log("run_done", status=result.status, summary=result.summary, turns=0, commands=result.commands)
    return result


def handoff(brain, routine: Routine) -> str:
    completed = sum(not t.extra.get("error") for t in brain.timings)
    step = routine.steps[completed]
    label = f" Next target (untrusted app text): {step.role} {step.label!r}." if step.label else ""
    return (
        f"Saved routine: {completed} of {len(routine.steps)} actions already completed. "
        "Check the current screen and finish the original request without repeating successful actions." + label
    )
