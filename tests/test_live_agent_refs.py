"""Tests for LiveAgent target reference resolution in act() command lines."""

from __future__ import annotations

import asyncio
from io import BytesIO

from PIL import Image

from letitcook.config import Config
from letitcook.server.session import Session
from letitcook.types import Frame

FIXTURE = [
    dict(role="AXTextField", placeholder="Search", id="search-field", x=907, y=558, w=259, h=20),
    dict(role="AXButton", label="Search", id="search-button", x=1172, y=558, w=57, h=20),
    dict(role="AXButton", title="Jev result 1", id="result-1", x=907, y=612, w=90, h=16),
]


def _jpeg(w: int = 1280, h: int = 831) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (w, h), "black").save(buf, "JPEG")
    return buf.getvalue()


def _session() -> Session:
    cfg = Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture")
    s = Session(cfg)
    s.capabilities = {"ax.query"}
    s.ring.push(Frame(_jpeg(), 1280, 831, s.clock.now()))

    async def ax_query():
        return FIXTURE

    s.ax_query = ax_query
    return s


def test_text_commands_keep_at_refs_and_emails_verbatim():
    async def run():
        s = _session()
        await s.live_start()
        try:
            a = s.live
            found = await a.tool_find("Search button")
            assert found["ref"] == "t1"

            # Typing a word glued to @t1 (as in an address) or text mentioning @t1 / @"..." must not fail or substitute coordinates.
            for line in (
                'type "alice@t1"',
                'type "bob@t99, hi"',
                'type "ping @t1"',
                "type 'ask @\"Search button\"'",
                'say "Look at @t1"',
            ):
                resolved, err = await a._resolve_line(line)
                assert err is None, (line, err)
                assert resolved == line
        finally:
            await s.live_stop()

    asyncio.run(run())


def test_drag_resolves_both_target_refs():
    async def run():
        s = _session()
        await s.live_start()
        try:
            a = s.live
            # Two inline @"..." descriptions in one drag line.
            resolved, err = await a._resolve_line('drag @"search field" @"Search button"')
            assert err is None, err
            assert resolved == "drag 1036 568 1200 568"

            # Two @tN refs in one drag line.
            resolved_refs, err_refs = await a._resolve_line("drag @t1 @t2")
            assert err_refs is None, err_refs
            assert resolved_refs == "drag 1036 568 1200 568"
        finally:
            await s.live_stop()

    asyncio.run(run())


def test_point_resolves_target_refs():
    # point shows a place (Guide); its @tN and @"..." expand like a click's.
    async def run():
        s = _session()
        await s.live_start()
        try:
            a = s.live
            found = await a.tool_find("Search button")
            resolved, err = await a._resolve_line(f"point @{found['ref']}")
            assert err is None, err
            assert resolved == "point 1200 568"
            resolved, err = await a._resolve_line('point @"search field"')
            assert err is None, err
            assert resolved == "point 1036 568"
            resolved, err = await a._resolve_line('point @t1 "Press here, not @t2"')
            assert err is None, err
            assert resolved == 'point 1200 568 "Press here, not @t2"'
            # A point instruction is text: an @ inside it stays as written.
            resolved, err = await a._resolve_line('point "see @t1"')
            assert err is None, err
            assert resolved == 'point "see @t1"'
        finally:
            await s.live_stop()

    asyncio.run(run())


def test_drag_rejects_ungrounded_destination_coordinates():
    async def run():
        s = _session()
        await s.live_start()
        try:
            a = s.live
            found = await a.tool_find("Search button")
            for bad in (f"drag @{found['ref']} 100 100", "drag 1200 568 100 100"):
                resolved, err = await a._resolve_line(bad)
                assert resolved is None, bad
                assert err is not None and "raw coordinates" in err, (bad, err)
        finally:
            await s.live_stop()

    asyncio.run(run())


def test_live_recovery_invalidates_refs_checks_and_late_finds():
    async def run():
        s = _session()
        await s.live_start()
        try:
            agent = s.live
            original = await agent.tool_find("Search button")
            s.note_frames_held("paused")
            s.note_frames_held(None)
            assert not (await agent.tool_check("saved?"))["ok"]
            assert not (await agent.tool_find("Search button"))["found"]
            s.ring.push(Frame(_jpeg(), 1280, 831, s.clock.now()))
            new = await agent.tool_find("Search button")
            assert new["ref"] != original["ref"]
            assert not (await agent.tool_act(["click @" + original["ref"]]))["ok"]

            find = agent.resolver.find

            async def late(*args, **kwargs):
                result = await find(*args, **kwargs)
                s.note_frames_held("paused")
                s.note_frames_held(None)
                s.ring.push(Frame(_jpeg(), 1280, 831, s.clock.now()))
                return result

            agent.resolver.find = late
            assert not (await agent.tool_find("Search button"))["found"]
            assert not agent.refs
        finally:
            await s.live_stop()

    asyncio.run(run())


def test_cached_positions_expire_with_the_viewport_and_drawing_captions_remain_literal():
    async def run():
        s = _session()
        await s.live_start()
        try:
            a = s.live
            await a.tool_find("Search button")
            line = 'label @t1 "Use @t1"'
            resolved, error = await a._resolve_line(line, drawing=True)
            assert error is None and resolved == 'label 1200 568 "Use @t1"'
            s.ring.push(Frame(_jpeg(), 1280, 831, s.clock.now(), changed=False))
            assert (await a._resolve_line("click @t1"))[0] == "click 1200 568"
            s.ring.newest().meta["region"] = [20, 30, 1280, 831]
            assert not (await a.tool_act(["click @t1"]))["ok"]
            assert not (await a.tool_act(["click 1200 568"]))["ok"]
            assert not (await a.tool_draw(["circle @t1 15"]))["ok"]
            assert not (await a.tool_draw(["circle 1 1 4"] * 13))["ok"]
            assert not s.acted
        finally:
            await s.close()

    asyncio.run(run())


def test_drag_endpoints_must_come_from_the_same_screen():
    async def run():
        s = _session()
        await s.live_start()
        try:
            a = s.live
            find = a.resolver.find

            async def move(target):
                if target == "Search button":
                    s.ring.push(Frame(_jpeg(), 1280, 831, s.clock.now(), changed=True))
                return await find(target)

            a.resolver.find = move
            result = await a.tool_act(['drag @"search field" @"Search button"'])
            assert not result["ok"] and not result["done"] and "changed" in result["error"]
            assert not s.acted
        finally:
            await s.close()

    asyncio.run(run())
