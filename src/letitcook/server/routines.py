"""Session-only routine lookup and gated replay. The client owns its local files."""

from __future__ import annotations

from ..brain.loop import RunResult
from ..clock import ActionTiming
from ..instant import visible_control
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


def match(routines: dict[str, Routine], text: str, *, exact: bool = False) -> Routine | None:
    verb, _, name = _key(text).partition(" ")
    if verb != "run":
        return None
    # Speech transcription often adds a final period. Prefer the exact name.
    if exact or name in routines:
        return routines.get(name)
    return routines.get(name.removesuffix("."))


async def replay(brain, routine: Routine, *, strict=False) -> RunResult | None:
    """None means the planner can take over. Never retry a possibly posted action.
    A replay posts input like a run, so it holds the acting lock (safety/acting.py)."""
    with brain.acting():
        return await _replay(brain, routine, strict)


async def _replay(brain, routine: Routine, strict: bool) -> RunResult | None:
    session = brain.executor.s
    brain.task = routine.request
    if not await brain.ring.wait_first():
        return RunResult("error", error="No screen frame for this routine")
    generation = brain.ring.generation
    search = None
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
        if brain.ring.blocked(generation):
            return RunResult("stopped", "Screen capture paused during the routine")
        if session.guard_tripped() or session.stopping:
            return RunResult("stopped")
        frame = brain.ring.newest()
        if not table or not frame or table.frame_seq != frame.seq or not table.fits(frame.width, frame.height):
            return None
        if strict and (
            session.current_table() is not table
            or any(el.get("layer") or el.get("dialog") for el in table.elements.values())
        ):
            return None
        cmd = step.resolve(table, routine.request)
        if cmd is None:
            return None
        if strict:
            brain.executor.bound_table = table
            el = cmd.args["element"]
            if not visible_control(el, table) or (step.action == "type" and el.get("value")):
                return None
            # For a two-control search, check the submit button before typing,
            # then resolve it again on the fresh frame with the verified value.
            if index == 1 and len(routine.steps) == 2 and step.action == "type" and routine.steps[1].action == "press":
                button = routine.steps[1].resolve(table, routine.request)
                if not button or not visible_control(button.args["element"], table):
                    return None
                search = table, (cmd.args["el"], button.args["el"])
            if index > 1 and not brain.cfg.dry_run and routine.steps[index - 2].action == "type":
                prior = routine.steps[index - 2].resolve(table, routine.request)
                if (
                    not prior
                    or not visible_control(prior.args["element"], table)
                    or prior.args["element"].get("value") != prior.args["text"]
                ):
                    return None
                if search:
                    original, controls = search
                    brain.executor.search = original.search_ref(controls, table, (prior.args["el"], cmd.args["el"]))
                    if not brain.executor.search:
                        return None
        brain.table = table
        now = brain.clock.now()
        timing = ActionTiming(1, index, cmd.raw, frame.t, now, now, now, now)
        await brain._dispatch(cmd, timing, frame)
        if brain.ring.blocked(generation):
            return RunResult("stopped", "Screen capture paused during the routine")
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
            if strict and step.action == "type":
                if await session.after_typing(table, frame) is None:
                    return None
                continue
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
