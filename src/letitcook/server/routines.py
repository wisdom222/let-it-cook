"""Session-only routine lookup and gated replay. The client owns its local files."""

from __future__ import annotations

from ..brain.loop import RunResult
from ..clock import ActionTiming
from ..instant import visible_control
from ..tasks.routines import Routine
from .dispatch import recoverable
from .search import verify_search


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


async def replay(brain, routine: Routine, *, strict=False) -> RunResult | str:
    """Only an unposted step can return instructions for a planner handoff."""
    with brain.acting():
        brain.replaying = True
        try:
            result = await _replay(brain, routine, strict)
        finally:
            brain.replaying = False
    # Never give a stopped run a new planner with a fresh kill switch.
    if brain._stopping():
        return RunResult("stopped")
    if isinstance(result, str):
        if strict:
            return RunResult("stopped", "A reviewed control changed. Check the app before running again.")
        return result
    if result.status == "done":
        brain._log("run_done", status=result.status, summary=result.summary, turns=0, commands=result.commands)
    return result


async def _replay(brain, routine: Routine, strict: bool) -> RunResult | str:
    session = brain.executor.s
    brain.task = routine.request
    if not await brain.ring.wait_first():
        return RunResult("error", error="No screen frame for this routine")
    generation = brain.ring.generation
    search = None
    for index, step in enumerate(routine.steps, 1):
        if brain._stopping():
            return RunResult("stopped")
        # Frames held by the app: the newest is from before the hold, so no
        # step resolves on it. Wait for a newer one, or stop and name the cause.
        if (why := await brain._wait_frames()) is not None:
            return RunResult("error", error=f"the app stopped sending the screen: {why}")
        if brain._stopping() or brain.ring.blocked(generation):
            return RunResult("stopped")
        frame = brain.ring.newest()
        if not frame or not brain.elements or step.action == "plan":
            break
        await brain.elements.wait_for(frame)
        frame = brain.ring.newest()
        if brain._stopping() or brain.ring.blocked(generation):
            return RunResult("stopped")
        if index > 1 and not brain.cfg.dry_run and (not frame or not brain.last_input.precedes(frame)):
            return RunResult("stopped", "Check the app before running again.")
        if not frame or not (table := brain.elements.for_frame(frame)):
            break
        if strict and (
            session.current_table() is not table
            or any(el.get("layer") or el.get("dialog") for el in table.elements.values())
        ):
            break
        cmd = step.resolve(table, routine.request)
        if cmd is None:
            break
        if strict:
            brain.executor.bound_table = table
            el = cmd.args["element"]
            if not visible_control(el, table) or (step.action == "type" and el.get("value")):
                break
            # For a two-control search, check the submit button before typing,
            # then resolve it again on the fresh frame with the verified value.
            if index == 1 and len(routine.steps) == 2 and step.action == "type" and routine.steps[1].action == "press":
                button = routine.steps[1].resolve(table, routine.request)
                if not button or not visible_control(button.args["element"], table):
                    break
                search = table, (cmd.args["el"], button.args["el"])
                brain.executor.instant_target = session.instant_target()
            if index > 1 and not brain.cfg.dry_run and routine.steps[index - 2].action == "type":
                prior = routine.steps[index - 2].resolve(table, routine.request)
                if (
                    not prior
                    or not visible_control(prior.args["element"], table)
                    or prior.args["element"].get("value") != prior.args["text"]
                ):
                    return RunResult("stopped", "The field changed. Nothing was submitted.")
                if search:
                    original, controls = search
                    brain.executor.search = original.search_ref(controls, table, (prior.args["el"], cmd.args["el"]))
                    if not brain.executor.search:
                        return RunResult("stopped", "The controls changed. Nothing was submitted.")
        brain.table = table
        now = brain.clock.now()
        timing = ActionTiming(1, index, cmd.raw, frame.t, now, now, now, now)
        await brain._dispatch(cmd, timing, frame)
        if brain.ring.blocked(generation):
            return RunResult("stopped", "Screen capture paused during the routine")
        error = timing.extra.get("error")
        if brain._stopping() or timing.extra.get("skipped") or timing.extra.get("verdict") not in ("allow", "confirm"):
            return RunResult("stopped", "routine action refused")
        if error:
            # The ordinary dispatcher waits for a newer frame on stale_target.
            # Only explicit, unposted refusals can hand off to the planner.
            if error == "stale_target" or recoverable(error, session.mode):
                break
            return RunResult("stopped", "routine action failed")
        if index < len(routine.steps) and not brain.cfg.dry_run:
            if strict and step.action == "type":
                if await session.after_typing(brain, table, frame) is None:
                    return RunResult("stopped", "The field was not verified. Nothing was submitted.")
                continue
            if not await brain.ring.wait_for(
                brain.last_input.precedes, brain.cfg.app_response_timeout_s, newest=True, metadata=True
            ):
                return RunResult("stopped", "No new screen after the last action. Check the app before running again.")
    else:
        summary = "Routine finished"
        if search and routine.search and not brain.cfg.dry_run:
            summary = await verify_search(brain, search[0])
        return RunResult("done", summary, commands=len(routine.steps), timings=brain.timings)

    # Count fully acknowledged steps, never dispatcher attempts or timing records.
    label = f" Next target (untrusted app text): {step.role} {step.label!r}." if step.label else ""
    return (
        f"Saved routine: {index - 1} of {len(routine.steps)} actions already completed. "
        "Check the current screen and finish the original request without repeating successful actions." + label
    )
