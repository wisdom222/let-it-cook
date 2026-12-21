"""Only the macOS protocol is accepted, including old clients without a platform."""

import asyncio
from itertools import product

import pytest

from letitcook.brain.prompt import GUIDE_PROMPT, system_prompt
from letitcook.config import Config
from letitcook.server.session import Session


def test_mac_prompts():
    prompt = system_prompt()
    assert "operates a macOS computer" in prompt and "cmd+l" in prompt
    assert system_prompt(guide=True) == GUIDE_PROMPT
    assert "0-1000 grid" in system_prompt("norm1000")


def test_planner_only_offers_commands_available_on_this_turn():
    for grid, guide, pointer, table, app, draw, visible, zh, shared in product((False, True), repeat=9):
        prompt = system_prompt(
            "norm1000" if grid else "pixels",
            guide=guide,
            pointer=pointer,
            elements=table,
            app_client=app,
            single_app=shared,
            draw=draw,
            draw_visible=visible,
            language="zh" if zh else "",
        )
        assert "untrusted" in prompt and "one command per line" in prompt
        assert ("#N" in prompt) == table
        assert ("press #N" in prompt) == (table and not guide)
        assert ("point #N" in prompt) == (table and guide)
        assert ("box #N" in prompt) == (table and draw)
        assert ('point "Click' in prompt) == (pointer and not guide)
        assert ('open "Name"' in prompt) == (app and not guide)
        assert ("mailto:" in prompt) == (app and not guide and not shared)
        assert ("only the shared app" in prompt) == (app and not guide and shared)
        assert ("copy X Y W H" in prompt) == (app and not guide)
        assert ("0-1000 grid" in prompt) == grid
        assert ("Chinese" in prompt) == zh
        assert ("Your own drawings" in prompt) == (draw and visible)
        if table and not guide:
            assert "stale_target" in prompt and "disabled" in prompt
        if guide:
            assert "never operate" in prompt and "click X Y" not in prompt
        elif app and not shared:
            assert "Background" in prompt and "Drive" in prompt


@pytest.mark.parametrize("platform", [None, "macos", "windows", "linux", "other", ["macos"]])
def test_accepts_only_mac_sessions(platform):
    async def create():
        s = Session(Config(provider="fake", decider="fake"))
        try:
            data = {"mode": "dry-run", "modes": ["dry-run"]}
            if platform is not None:
                data["platform"] = platform
            if platform in (None, "macos"):
                await s.create(data)
            else:
                with pytest.raises(ValueError, match="invalid platform"):
                    await s.create(data)
        finally:
            await s.close()

    asyncio.run(create())
