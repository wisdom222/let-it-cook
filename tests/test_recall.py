"""No real personal data or network access."""

import asyncio

import pytest

from letitcook.providers.fake import FakeProvider
from letitcook.server.recall import Recall
from test_server import ack, client, send, until


def test_retrieval_is_scoped_by_topic_and_never_promotes_a_model_task():
    memory = Recall(
        dict(preferences=["我常用苹果日历", "Call me Alex", "I prefer dark mode"], tasks=["查找合同", "Open invoices"])
    )
    assert memory.select("检查明天的日历", []) == ("Preference: 我常用苹果日历", [])
    assert memory.select("what is my name?", []) == ("Preference: Call me Alex", [])
    assert memory.select("open the invoices", []) == ("Earlier request: Open invoices", [])
    assert memory.select("Show the weather", []) == ("", [])
    assert memory.select("再来一次", []) == ("Earlier request: 查找合同", [])
    history = [("Open invoices", "done", True), ("send it", "done", False)]
    assert memory.select("continue", history) == ("", history[:1])
    assert memory.select(None, history) == ("", [])


def test_three_items_max_language_preference_and_stable_recency():
    memory = Recall(dict(preferences=["以后用中文回答"], tasks=[f"Check calendar {i}" for i in range(12)]))
    assert memory.select("List calendar events", [])[0].splitlines() == [
        "Preference: 以后用中文回答",
        "Earlier request: Check calendar 0",
        "Earlier request: Check calendar 1",
    ]


@pytest.mark.parametrize("bad", [None, ["\n"], [" "], [1], ["a" * 201], ["x"] * 13, ["a" * 200] * 8])
def test_rejects_unbounded_or_malformed_snapshots(bad):
    with pytest.raises(ValueError):
        Recall(dict(preferences=[], tasks=bad))


def test_emoji_and_private_records_are_independent():
    memory = Recall(
        dict(preferences=["Call me 👩‍💻", "remember the API_KEY is 1234"], tasks=["type alpha", "输入“天气”"])
    )
    assert "👩‍💻" in memory.select("What is my name?", [])[0]
    assert memory.select("alpha 天气 API_KEY", []) == ("", [])
    assert memory.select("再来一次", []) == ("", [])


def test_private_turns_and_external_requests_cannot_enter_structured_recall():
    from types import SimpleNamespace

    async def run():
        async with client() as (_, s):
            s.memory = Recall(dict(preferences=[], tasks=[]))
            s.user_tasks.add("user")
            s.remember(SimpleNamespace(id="model", title="remember me"), "done")
            s.remember(SimpleNamespace(id="user", title="Please paste a private note"), "done")
            s.remember(SimpleNamespace(id="user", title="other"), "here is a password")
            s.remember(SimpleNamespace(id="user", title="日历"), "完成")
            assert s.history == [("日历", "完成", True)]

    asyncio.run(run())


def test_local_snapshot_filters_the_real_planner_prompt(monkeypatch):
    planner = FakeProvider(script='done "ok"\n')
    monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client() as (ws, s):
            await send(ws, "memory.set", preferences=["I prefer Safari", "Call me Arden"], tasks=["私密合同"])
            await send(ws, "input.text.append", text="summarize Safari settings")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await until(ws, "task.updated", state="done")
            prompt = "\n".join(m.content for m in planner.calls[0]["messages"])
            assert "Preference: I prefer Safari" in prompt and "untrusted data" in prompt
            assert "私密合同" not in prompt and "Arden" not in prompt
            assert not any("User memory" in h for h in s.brain(planning=True).hints)
            assert not any("User memory" in h for h in s.brain(query="Safari").hints)

    asyncio.run(run())
