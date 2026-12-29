"""Refresh locally without more uploads: when the screen changes during a
turn, the brain reads the accessibility table the client sends for that
frame and asks a model about a stale plan only when the table changed."""

import asyncio
from unittest.mock import patch

import pytest

from letitcook.decide.fake import FakeDecider
from letitcook.elements import ElementStore
from letitcook.types import Frame
from test_brain import DISPLAY, make

W, H = 1280, 831
EL = [
    {"n": 1, "role": "AXTextField", "placeholder": "Search", "x": 40, "y": 120, "w": 600, "h": 40},
    {"n": 2, "role": "AXButton", "title": "Search", "x": 660, "y": 120, "w": 120, "h": 40},
]
BANNER = [0, 700, W, 131]  # 12% of the frame: big enough to be asked about before


def _table(seq, table="e1", elements=EL):
    return {"table": table, "frame_seq": seq, "frame": [W, H], "elements": elements}


def _brain(decider=None):
    brain, provider, backend, d = make(['done "x"\n'], decider=decider)
    brain.elements = ElementStore()
    brain.elements.receive(_table(1))
    brain.table = brain.elements.latest
    brain.task = "search for Jev"  # set by run(); the watch puts it in its question
    return brain, d


def _frame(seq, t=1.0, windows=1, rect=BANNER):
    f = Frame(b"\xff\xd8" + bytes([seq]), W, H, t, display=DISPLAY, changed=True)
    f.seq = seq
    f.meta.update(changed_rect=rect, windows=windows)
    return f


def test_an_unchanged_table_means_no_upload():
    brain, _ = _brain()
    base = _frame(1, 0.0)

    async def go():
        brain.elements.receive({"table": "e1", "frame_seq": 2, "frame": [W, H], "unchanged": True})
        return await brain._same_elements(_frame(2), base)

    assert asyncio.run(go())


def test_identical_pixels_and_ax_do_not_validate_a_different_mac_viewport():
    from letitcook.commands import parse_line
    from letitcook.server.dispatch import stale

    brain, _ = _brain()
    base = _frame(1)
    base.meta.update(display=1, scale=2, region=[-800, 20, 600, 400])
    brain.elements.receive(_table(2))
    for change in (
        dict(display=2),
        dict(scale=1),
        dict(region=[-799, 20, 600, 400]),
        dict(windows=2),
        dict(window_revision=1),
        dict(front=2),
    ):
        current = _frame(2)
        current.jpeg = base.jpeg
        current.meta = dict(base.meta, changed_rect=[]) | change
        assert not brain._small_change(current, base)
        assert not asyncio.run(brain._same_elements(current, base))
        assert stale(parse_line("click 10 20"), base, current, base.t)
        assert not stale(parse_line("inspect 10 20 25 25"), base, current, base.t)
    current.meta = dict(base.meta, changed_rect=[])
    current.generation += 1
    assert stale(parse_line("drag 4 5 6 7"), base, current, base.t)


def test_a_new_table_with_the_same_contents_is_still_the_same():
    brain, _ = _brain()

    async def go():
        brain.elements.receive(_table(2, table="e2"))
        return await brain._same_elements(_frame(2), _frame(1, 0.0))

    assert asyncio.run(go())


def test_changed_elements_need_the_model():
    brain, _ = _brain()
    dialog = EL + [
        {"n": 3, "role": "AXButton", "title": "Delete", "dialog": "Delete it?", "x": 500, "y": 400, "w": 80, "h": 30}
    ]

    async def go():
        brain.elements.receive(_table(2, table="e2", elements=dialog))
        return await brain._same_elements(_frame(2), _frame(1, 0.0))

    assert not asyncio.run(go())


def test_a_changed_value_needs_the_model():
    brain, _ = _brain()
    typed = [dict(EL[0], value="something else"), EL[1]]

    async def go():
        brain.elements.receive(_table(2, table="e2", elements=typed))
        return await brain._same_elements(_frame(2), _frame(1, 0.0))

    assert not asyncio.run(go())


def test_when_it_cannot_tell_it_asks():
    async def go():
        brain, _ = _brain()
        no_read = await brain._same_elements(_frame(2), _frame(1, 0.0))  # no table for frame 2 yet
        brain.elements.receive({"table": "e1", "frame_seq": 3, "frame": [W, H], "unchanged": True})
        new_window = await brain._same_elements(_frame(3, windows=2), _frame(1, 0.0))
        brain.table = None  # full-screen sessions send no tables
        no_table = await brain._same_elements(_frame(3), _frame(1, 0.0))
        return no_read, new_window, no_table

    assert asyncio.run(go()) == (False, False, False)


def _watch(brain, tables, rects=(BANNER, BANNER, BANNER)):
    """Run the stale-plan watch while changed frames arrive (the banner by
    default), each followed by the client's table read for it."""

    async def go():
        brain._last_dispatch_t = None
        watch = asyncio.create_task(brain._replan_watch(brain.ring.newest()))
        async with asyncio.timeout(3):
            for table, rect in zip(tables, rects):
                seq = table["frame_seq"]
                brain.ring.push(_frame(seq, brain.clock.now(), rect=rect), seq=seq)
                brain.elements.receive(table)
                while not brain.ring._waiters and not watch.done():
                    await asyncio.sleep(0.001)
            if watch.done():
                await watch
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)

    first = tables[0]["frame_seq"] - 1
    brain.ring.push(_frame(first, brain.clock.now(), rect=[0, 0, W, H]), seq=first)
    asyncio.run(go())


def _asked(decider):
    return [c for c in decider.calls if "needs_replan" in c["questions"]]


def _same(*seqs, table="e1"):
    return [{"table": table, "frame_seq": s, "frame": [W, H], "unchanged": True} for s in seqs]


def test_change_during_ax_read_uses_the_planners_frame_and_skips_a_later_caret(monkeypatch):
    async def no_poll(*args):
        raise AssertionError("a pending dialog should be checked immediately")

    async def run():
        brain, decider = _brain(FakeDecider({"needs_replan": 0.9}))
        base = brain.ring.push(_frame(1, rect=[]))
        # The window moved with identical pixels before the watch even started.
        moved = brain.ring.push(_frame(2, rect=[]))
        moved.changed = False
        moved.meta["region"] = [-100, 0, W, H]
        with patch.object(decider, "decide", wraps=decider.decide) as decide:
            async with asyncio.timeout(1):
                await brain._replan_watch(base)
            assert decide.await_args.kwargs["images"] == [moved]
        assert brain.interrupted.is_set()

        # During a burst choose the newest significant change, even when an
        # unrelated cursor blink is the newest JPEG. Timestamps can tie.
        brain.interrupted.clear()
        dialog = brain.ring.push(_frame(3, windows=2, rect=[4, 3, 10, 12]))
        brain.ring.push(_frame(4, rect=[2, 3, 1, 12]))
        with patch.object(decider, "decide", wraps=decider.decide) as decide:
            async with asyncio.timeout(1):
                await brain._replan_watch(base)
            assert decide.await_args.kwargs["images"] == [dialog]

    monkeypatch.setattr(asyncio, "sleep", no_poll)
    asyncio.run(run())


def test_jpeg_waits_for_mac_metadata_and_an_idle_watch_detaches_on_hold():
    async def run():
        brain, decider = _brain(FakeDecider({"needs_replan": 0.9}))
        base = brain.ring.push(_frame(1))
        base.meta.update(client_ts=1, meta_received=True)
        watch = asyncio.create_task(brain._replan_watch(base))
        f = brain.ring.push(_frame(2))
        f.meta = {"client_ts": 2}
        await asyncio.sleep(0)
        assert brain.ring._waiters and not decider.calls
        f.meta.update(meta_received=True, changed_rect=[4, 5, 1, 12], windows=1)
        brain.ring.notify()
        await asyncio.sleep(0.08)  # even after the grace period this is just a caret
        assert not decider.calls and brain.ring._waiters
        brain.ring.set_held(True)
        brain.ring.set_held(False)
        brain.ring.push(_frame(1, windows=2), seq=1)
        async with asyncio.timeout(1):
            await watch
        assert not decider.calls and not brain.ring._waiters

    asyncio.run(run())


def test_indeterminate_bounds_and_changed_table_coverage_cannot_hide_a_change():
    brain, _ = _brain()
    for rect in (
        [1, 2, 3],
        [0, 0, -1, 40],
        [0, 1, 0, 2],
        [0, 0, "bad", 1],
        [0, 0, True, 1],
        [0, H, 2, 1],
        [1, 0, W, 5],
    ):
        f = _frame(2, rect=rect)
        assert f.changed_rect is None and not brain._small_change(f)
    brain.elements.receive(dict(_table(2, "e2"), truncated=True))
    assert not asyncio.run(brain._same_elements(_frame(2), _frame(1)))


def test_a_busy_banner_is_asked_about_once_then_sends_no_frame():
    """The first change in an area gets its frame asked about; the same area
    changing again with the table unchanged does not."""
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    _watch(brain, _same(2, 3, 4))
    assert len(_asked(decider)) == 1 and brain.replans_skipped == 2


DIALOG = [440, 300, 400, 200]  # the middle of the window, away from the banner


@pytest.mark.parametrize("case", ["timeout", "undecided", "weak", "different bounds", "truncated", "new plan"])
def test_only_a_checked_repeating_area_in_this_plan_can_skip_a_screen(case):
    brain, decider = _brain(FakeDecider({"needs_replan": 0.1}))
    decide = decider.decide
    seen = []

    async def check(*args, **kwargs):
        seen.append(kwargs["images"][0].seq)
        if len(seen) == 1 and case == "timeout":
            raise TimeoutError
        answers = await decide(*args, **kwargs)
        if len(seen) == 1 and case in ("undecided", "weak"):
            answers[0].probability = 0.5 if case == "undecided" else 0.55
        return answers

    decider.decide = check
    if case == "truncated":
        brain.table.truncated = True
    if case == "new plan":
        _watch(brain, _same(2))
        _watch(brain, _same(3))
    else:
        first = [0, 0, W, H] if case == "different bounds" else BANNER
        _watch(brain, _same(2, 3), rects=(first, BANNER))
    assert len(seen) == 2 and not brain.replans_skipped


def test_a_dialog_drawn_only_in_pixels_is_asked_about():
    """A canvas dialog (no accessibility roles) leaves the table as it was;
    it appears in a new area, so its frame goes to the model."""
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    _watch(brain, _same(2, 3, 4, 5), rects=(BANNER, BANNER, DIALOG, BANNER))
    asked = _asked(decider)
    assert len(asked) == 2 and all(c["images"] == 1 for c in asked)  # the banner once, the dialog
    assert brain.replans_skipped == 2


def test_a_change_past_the_table_caps_is_asked_about():
    """A table cut at the element or node cap cannot show what changed past
    it: the same table, a change in a new area, so it asks."""
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    _watch(brain, _same(2, 3), rects=([0, 0, W, 300], [0, 400, W, 300]))
    assert len(_asked(decider)) == 2 and brain.replans_skipped == 0


def test_the_same_contents_under_a_new_table_id_in_a_new_area_is_asked_about():
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    _watch(brain, [_table(2, "e2"), _table(3, "e3")], rects=(BANNER, DIALOG))
    assert len(_asked(decider)) == 2 and brain.replans_skipped == 0


def test_another_apps_window_over_the_target_is_asked_about():
    """Another app's window is not in the target's window count or table:
    only the pixels change, in a new area."""
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    _watch(brain, _same(2, 3, 4), rects=(BANNER, BANNER, [200, 100, 700, 500]))
    assert len(_asked(decider)) == 2 and brain.replans_skipped == 1


def test_no_changed_area_means_it_asks():
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    _watch(brain, _same(2, 3), rects=(None, None))
    assert len(_asked(decider)) == 2 and brain.replans_skipped == 0


@pytest.mark.parametrize("transient", [False, True])
def test_a_dialog_that_opens_is_still_asked_about_with_its_frame(transient):
    decider = FakeDecider({"risk": 0, "needs_replan": 0.05})
    brain, _ = _brain(decider)
    dialog = EL + [
        {"n": 3, "role": "AXButton", "title": "OK", "dialog": "Session expired", "x": 500, "y": 400, "w": 80, "h": 30}
    ]
    outer = EL if transient else dialog
    tables = [_table(2, "e2", outer), _table(3, "e3", dialog), _table(4, "e4", outer)]
    _watch(brain, tables)
    asked = [c for c in decider.calls if "needs_replan" in c["questions"]]
    assert len(asked) == 3 and all(c["images"] == 1 for c in asked)
    assert brain.replans_skipped == 0
