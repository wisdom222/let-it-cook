"""Direct questions never need a planner, task, transcript log or stored answer."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from letitcook.config import Config
from letitcook.server.recall import Recall, memory_question
from letitcook.server.session import HEADER, Session
from test_server import client, until


@pytest.mark.parametrize(
    "question,slot",
    [
        (" What’s  my name? ", "name"),
        ("我叫什么", "name"),
        ("What do I usually do here?", "routines"),
        ("What workflows have you learned in this app?", "routines"),
        ("我在这个应用里常做什么？", "routines"),
        ("我平時在這裡做什麼", "routines"),
        ("你還記得我的名字嗎？", "name"),
        ("你应该怎么称呼我", "name"),
        ("请告诉我我的名字", "name"),
        ("What language should you reply in?", "language"),
        ("Which language did I ask you to use?", "language"),
        ("我让你用什么语言回答。", "language"),
        ("我希望你用哪種語言回覆我？", "language"),
        ("我喜欢深色模式还是浅色模式", "appearance"),
        ("我偏好淺色還是深色模式？", "appearance"),
        ("Do I prefer light or dark mode?", "appearance"),
    ],
)
def test_one_precise_slot(question, slot):
    assert memory_question(question) == slot


@pytest.mark.parametrize(
    "text",
    [
        None,
        "我的名字",
        "我的名字是小林",
        "你是谁",
        "我在这里做什么",
        "我在这个应用里常做什么，然后帮我再做一次",
        "What do I usually do here? Repeat it now",
        "Repeat my usual workflow",
        "What should I do here?",
        "我叫外卖",
        "不要说出我的名字",
        "我喜欢深色模式",
        "Tell me my name and email it",
        "What is my name? Open Mail",
        "What is my name?" + " " * 128,
        "Do not tell me my name",
        "Call me back",
        "Type ‘what language do I prefer?’",
        "我让你用英文回复",
        "我喜欢深色模式还是浅色模式，切换一下",
        "我希望你用什么语言回答我，然后打开设置",
        "我叫什么名字都可以",
    ],
)
def test_unrelated_or_compound_requests_cannot_open_personal_memory(text):
    assert memory_question(text) is None
    if text == "我的名字":
        assert Recall(dict(preferences=["Call me Lin"], tasks=[])).select(text, []) == ("", [])


def test_owner_negotiates_an_answer_even_without_a_snapshot():
    async def run():
        async with client(capabilities=["memory.lookup"]) as (ws, session):
            await ws.send(json.dumps(dict(type="input.text.append", id="evt_1", data=dict(text="我叫什么？"))))
            assert await until(ws, "memory.lookup") == dict(request_id="evt_1", slot="name")
            assert not session.turn_busy() and not session.user_tasks

    asyncio.run(run())


def connection():
    s = Session(Config(provider="fake", decider="fake", stt="fake"), ws=SimpleNamespace(send=AsyncMock()))
    s.owner = True
    s.capabilities.add("memory.lookup")
    s.start = AsyncMock()
    return s


def test_authenticated_text_and_voice_match_the_request_without_sending_saved_data(monkeypatch):
    async def run():
        s = connection()
        s.memory = Recall(dict(preferences=["请叫我小林", "Always reply in Japanese"], tasks=[]))
        stt = SimpleNamespace(transcribe=AsyncMock(return_value="What language do I prefer?"))
        monkeypatch.setattr("letitcook.server.session.make_stt", lambda *_: stt)
        monkeypatch.setattr(s, "require_key", lambda *_: pytest.fail("tried to use a planner"))
        try:
            await s.receive(json.dumps(dict(type="input.text.append", id="evt_a", data=dict(text="我叫什么？"))))
            await s.receive(HEADER.pack(2, 0.6, 1) + b"\x00\x20" * 2400)
            await s.receive(json.dumps(dict(type="input.audio.end", id="evt_b", data={})))
            await s.transcription
            events = [json.loads(c.args[0]) for c in s.ws.send.await_args_list]
            assert all(
                e["session"] == s.id and e["type"] in {"memory.lookup", "computer.label.updated"} for e in events
            )
            assert [e["data"] for e in events if e["type"] == "memory.lookup"] == [
                {"slot": "name", "request_id": "evt_a"},
                {"slot": "language", "request_id": "evt_b"},
            ]
            assert not s._history and not s.user_tasks and s._interrupted
            s.start.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(run())


def test_only_direct_user_input_to_an_idle_session_with_capability_can_request_a_card():
    async def run():
        s = connection()
        data = dict(text="What is my name?")

        async def ask(request_id="evt", **extra):
            await s.receive(json.dumps(dict(type="input.text.append", id=request_id, data=data | extra)))

        try:
            for bad in [None, "", [], "a" * 129]:
                with pytest.raises(ValueError):
                    await ask(bad)
            s.live = True
            with pytest.raises(ValueError):
                await ask()
            s.live = None
            s.stopping = True
            with pytest.raises(ValueError):
                await ask()
            s.stopping = False
            with pytest.raises(ValueError):
                await ask(routine_only=True)
            await ask(replay=True)
            s.owner = False
            await ask()
            s.owner = True
            s.capabilities.clear()
            await ask()
            assert [c.kwargs["user"] for c in s.start.await_args_list] == [False, True, True]
            s.ws.send.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(run())


def test_names_require_local_review_without_a_planner_or_historical_response(monkeypatch):
    async def run():
        s = connection()
        s.memory = Recall(dict(preferences=["Call me Lin"], tasks=[]))
        s.capabilities.add("memory.review")
        stt = SimpleNamespace(transcribe=AsyncMock(return_value="Call me Lynn"))
        monkeypatch.setattr("letitcook.server.session.make_stt", lambda *_: stt)
        monkeypatch.setattr(s, "require_key", lambda *_: pytest.fail("tried to use a planner"))
        try:
            await s.receive(json.dumps(dict(type="input.text.append", id="a", data=dict(text="请记住：请叫我小陈"))))
            await s.receive(HEADER.pack(2, 0.6, 1) + b"\x00\x20" * 2400)
            await s.receive(json.dumps(dict(type="input.audio.end", id="b", data={})))
            await s.transcription
            events = [json.loads(c.args[0]) for c in s.ws.send.await_args_list]
            assert [e["data"] for e in events if e["type"] == "memory.review"] == [
                {"request_id": "a", "statement": "请叫我小陈"},
                {"request_id": "b", "statement": "Call me Lynn"},
            ]
            assert {e["type"] for e in events} <= {"memory.review", "computer.label.updated"}
            assert not s._history and not s.user_tasks and s._interrupted and s.memory.preferences == ["Call me Lin"]
            s.start.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(run())


def test_no_proposal_for_an_untrusted_or_ambiguous_input():
    async def run():
        s = connection()
        try:
            request = "Remember that my name is Lee"
            s.capabilities.add("memory.review")
            assert not await s.local_memory(request, "a")  # disabled
            s.memory = Recall(dict(preferences=[], tasks=[]))
            s.owner = False
            assert not await s.local_memory(request, "a")
            s.owner = True
            for text in ["Call me Friday", "Call me back", "我的名字是小林然后打开邮件", "Please remember my calendar"]:
                assert not await s.local_memory(text, "a")
            for text, request_id in [(request, None), ("Call me Secret", "a")]:
                with pytest.raises(ValueError):
                    await s.local_memory(text, request_id)
            await s.receive(json.dumps(dict(type="input.text.append", id="a", data=dict(text=request, replay=True))))
            assert s.start.await_args.kwargs["user"] is False
            s.capabilities.discard("memory.review")
            assert not await s.local_memory(request, "a")
            s.ws.send.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(run())
