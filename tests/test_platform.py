"""Only the macOS protocol is accepted, including old clients without a platform."""

import asyncio

import pytest

from letitcook.brain.prompt import GUIDE_PROMPT, system_prompt
from letitcook.config import Config
from letitcook.server.session import Session


def test_mac_prompts():
    prompt = system_prompt()
    assert "operates a macOS computer" in prompt and "cmd+l" in prompt
    assert system_prompt(guide=True) == GUIDE_PROMPT
    assert "0-1000 grid" in system_prompt("norm1000")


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
