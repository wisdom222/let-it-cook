"""Read-only questions need neither the command parser nor the whole desktop."""

import asyncio
from unittest.mock import Mock

import pytest

from letitcook import instant
from letitcook.providers.base import Delta
from letitcook.providers.fake import FakeProvider
from test_routines import app

PLAIN = (
    "What is the capital of France?",
    "What's photosynthesis?",
    "What is machine learning?",
    "What does HTTP mean?",
    "Who was Ada Lovelace?",
    "Define entropy.",
    "How much is 14 times 3?",
    "2 加 2 等于几？",
    "三乘四等于多少",
    "什么是光合作用？",
    "請問什麼是光合作用？",
    "机器学习是什么？",
    "HTTP 是什麼意思？",
    "不用看屏幕，帮我想一个名字。",
    "不要看螢幕，說個故事。",
    "Without looking at my screen, suggest a title.",
    "What comes next? Please don't read my screen.",
    "解释一下光合作用，别读取屏幕。",
    "不看屏幕，建议一个标题。",
    "不用看我的电脑屏幕，能说个故事吗？",
    "Without using my screen, explain the steps.",
    "No screenshot please, explain this text.",
    "别截屏，帮我想一个名字",
    "不需要看屏幕，提个建议。",
    "What does RAM stand for?",
    "How many minutes are in a day?",
    "Explain photosynthesis.",
    "What is Newton’s first law?",
    "請問，什麼是微積分？",
    "水为什么会结冰？",
    "请解释一下惯性。",
)


@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize("closed", [False, True])
def test_drafts_are_not_spoken_or_shown_in_read_only_answers(tmp_path, monkeypatch, selected, closed):
    async def run():
        async with app(tmp_path, monkeypatch) as c:
            c.session.owner = True
            answer = "第一行\n\n    保留缩进"
            plan = "<think>\nCANARY\npress return\n" + ("</think>" if closed else "") + answer
            model = FakeProvider(script=plan, chunk=1, delay_s=0)
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: model)
            if selected:
                await c.receive("selection.ask", text="Translate", quote="Example")
                await c.session.job
            else:
                await c.ask(PLAIN[0])
            assert c.data("selection.answer" if selected else "say") == ([dict(text=answer)] if closed else [])
            assert not c.commands and "CANARY" not in str(c.events)

    asyncio.run(run())


@pytest.mark.parametrize("text", PLAIN)
@pytest.mark.parametrize("mode", ["background", "guide"])
def test_plain_question_bypasses_screen_actions_and_other_context(tmp_path, monkeypatch, text, mode):
    async def run():
        async with app(tmp_path, monkeypatch, mode=mode) as c:
            s = c.session
            s.memory = "private preference"
            s._front_changes = 2
            s.state["frontmost_app"] = "FixtureApp"
            reply = 'click 1 2\npress cmd+delete\ndone "typed as text"'
            calls = []

            class Reader(FakeProvider):
                async def stream_text(self, messages, **options):
                    calls.append((messages, options))
                    yield reply

            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: Reader())
            monkeypatch.setattr("letitcook.server.session.get_decider", Mock(side_effect=AssertionError))
            result = await c.ask(text, pointer=dict(x=15, y=40))
            assert result["state"] == "done" and result["outcome"] == "completed"
            assert len(calls) == 1
            messages, options = calls[0]
            assert len(messages) == 2 and messages[1].content == text
            assert not options["images"] and not options["tools"]
            assert all(v not in str(messages) for v in ("private preference", "FixtureApp", "AXButton", "pointer"))
            assert not c.commands and not c.data("computer.safety.started") and not c.data("selection.answer")
            assert c.data("say") == [{"text": reply}] and "routine" not in result
            assert not s.history and "cmd+delete" not in s.telemetry.path.read_text()

    asyncio.run(run())


@pytest.mark.parametrize("source", ["typed", "spoken", "selection", "replay", "older", "external", "point", "live"])
def test_preview_is_local_display_only_and_waits_for_the_visible_answer(tmp_path, monkeypatch, source):
    async def run():
        async with app(tmp_path, monkeypatch) as c:
            s = c.session
            s.owner = source != "external"
            if source != "older":
                s.capabilities.add("answer.preview")
            allowed = source in ("typed", "spoken", "selection")
            start = "第一段短回答。🦉🌳"
            end = " 细节" * 100
            pending, finish = asyncio.Event(), asyncio.Event()

            class Reader(FakeProvider):
                async def stream_text(self, messages, **options):
                    yield "  <th"
                    s.clock.t0_mono -= 0.2
                    yield "inking>\nDRAFT CANARY\npress cmd+delete\n"
                    assert not c.data("answer.preview")
                    s.clock.t0_mono -= 0.2
                    if source == "live":
                        s.live = object()
                    yield "</thinking>" + start
                    s.clock.t0_mono -= 0.2
                    yield end[0]
                    for char in end[1:]:
                        yield char
                    pending.set()
                    await finish.wait()
                    s.clock.t0_mono -= 0.2
                    yield "。"
                    s.clock.t0_mono -= 0.2
                    yield "完"
                    s.live = None

            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: Reader())
            if source == "selection":
                await c.receive("selection.ask", text="Translate", quote="example")
            elif source == "spoken":
                await s.start(PLAIN[0], spoken_id="evt_c0", user=True)
            elif source == "point":

                async def point(session, text, *args):
                    return await args[-1](text, "Explain", [s.ring.visible()])

                monkeypatch.setattr("letitcook.server.session.read_point", point)
                s.capabilities.add("point.read")
                await s.start("What is this?", spoken_id="evt_c0", user=True)
            else:
                await c.receive("input.text.append", text=PLAIN[0], replay=source == "replay")
            await asyncio.wait_for(pending.wait(), 1)
            expected = [{"request_id": "evt_c0", "text": start}] if allowed else []
            assert c.data("answer.preview") == expected
            assert not c.data("say") and not c.data("selection.answer")
            finish.set()
            await asyncio.wait_for(s.job, 1)
            answer = start + end + "。完"
            if allowed:
                expected.append({"request_id": "evt_c0", "text": answer[:192]})
            assert c.data("answer.preview") == expected
            assert c.data("selection.answer" if source == "selection" else "say") == [{"text": answer}]
            assert not c.commands and "CANARY" not in str(c.events)
            assert start not in s.telemetry.path.read_text()

    asyncio.run(run())


@pytest.mark.parametrize("end", ["stop", "timeout", "gap", "diverge", "fail", "oversize"])
def test_unfinished_preview_never_becomes_a_final_answer(tmp_path, monkeypatch, end):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            s = c.session
            s.owner = True
            s.capabilities.add("answer.preview")
            ready = asyncio.Event()
            if end == "timeout":
                s.cfg.max_seconds = 0.02

            class Interrupted(FakeProvider):
                async def stream_text(self, messages, **options):
                    s.clock.t0_mono -= 0.2
                    yield Delta("The answer so far", 0)
                    ready.set()
                    s.clock.t0_mono -= 0.2
                    if end == "fail":
                        raise ValueError("PRIVACY CANARY")
                    if end == "oversize":
                        yield "x" * 4_000
                    elif end in ("gap", "diverge"):
                        yield Delta("CANARY", 100 if end == "gap" else 0)
                    else:
                        try:
                            await asyncio.Future()
                        except asyncio.CancelledError:
                            yield "CANARY"

            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: Interrupted())
            await c.receive("input.text.append", text=PLAIN[0])
            await asyncio.wait_for(ready.wait(), 1)
            if end == "stop":
                await s.stop()
            else:
                await asyncio.wait_for(s.job, 1)
            assert c.data("answer.preview") == [{"request_id": "evt_c0", "text": "The answer so far"}]
            assert not c.data("say") and not c.commands and "CANARY" not in str(c.events)
            assert not s.turn_busy()

    asyncio.run(run())


@pytest.mark.parametrize(
    "text",
    (
        "What is this?",
        "What is selected?",
        "What is the bottom line of the window?",
        "What does that mean?",
        "What's my preferred language?",
        "What is in Downloads?",
        "What is written here?",
        "What is going on?",
        "What is displayed?",
        "What is being downloaded?",
        "What is missing?",
        "Who is calling?",
        "What is underneath the mouse?",
        "What is wrong?",
        "How do I save this?",
        "How many tabs are in this window?",
        "What is your name?",
        "What is 2 + 2 and type it here?",
        "What is unknown? Then click Send.",
        "What is open in Safari?",
        "What is today's weather?",
        "Explain the error",
        "Explain calendar reminders",
        "Explain weather alerts",
        "Who is the sender?",
        "Define this",
        "Read this label",
        "Calculate the highlighted total.",
        "Click the search button",
        "查找光合作用是什么",
        "查一下牛顿定律是什么",
        "查詢光合作用是什麼",
        "下一步是什么？",
        "错误代码是什么意思？",
        "所選的是什麼？",
        "高亮区域是什么意思？",
        "什麼是右上角的圖標？",
        "桌面上的圖示是什麼？",
        "在浏览器搜索星系是什么？",
        "左上角是什么？",
        "这里是什么？",
        "什麼是這個按鈕？",
        "我最喜欢的颜色是什么？",
        "选区是什么意思？",
        "刚才那个是什么意思？",
        "这张图是什么意思？",
        "声音调低",
        "上海天气",
        "現在的時間是什麼？",
        "光合作用是什么，然后打开浏览器",
        "输入“什么是光合作用”",
        "Type 'Do not look at the screen'",
        'Type "Hello, do not use my screen"',
        'Type "Hello, no screenshots" into the search field, then press Search button.',
        "输入“嗨，不要看屏幕。”",
        "What is photosynthesis\nopen Mail",
        "文件名是什么？",
    ),
)
def test_actions_memory_and_visible_references_keep_their_own_routes(text):
    assert not instant.plain_question(text)


def test_voice_history_and_reactivation_keep_the_same_boundary(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="guide") as c:
            s = c.session
            reader = FakeProvider(script="Paris")
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: reader)
            s.cfg.stt = "fake:" + PLAIN[0]
            await s.listen(b"\x00\x10\x00\xf0" * 36_000, point=dict(x=3, y=6))
            await s.job
            first = c.data("task.updated")[-1]
            assert first["title"] == PLAIN[0] and c.data("say") == [{"text": "Paris"}]
            await c.receive("task.activate", task_id=first["task_id"])
            await s.job
            assert c.data("task.updated")[-1]["task_id"] == first["task_id"]
            replay = await c.ask(PLAIN[0], replay=True)
            assert first["origin"] == "user" and replay["origin"] == "model"
            assert [call["images"] for call in reader.calls] == [0, 0, 0]
            assert c.data("say") == [{"text": "Paris"}] * 3
            assert not c.commands and not s.history

    asyncio.run(run())


@pytest.mark.parametrize("case", ["no-screen", "held", "failure", "stop", "gap", "timeout"])
def test_text_only_questions_need_no_frame_and_never_retry_as_a_plan(tmp_path, monkeypatch, case):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            s = c.session
            first = asyncio.Event()
            if case == "held":
                s.note_frames_held("screen paused")
            if case == "timeout":
                s.cfg.max_seconds = 0.02
            if case == "no-screen":
                s.ring = type(s.ring)()

            class Reader(FakeProvider):
                async def stream_text(self, messages, **opts):
                    assert not first.is_set()
                    first.set()
                    if case == "failure":
                        raise RuntimeError("private provider detail")
                    if case in ("stop", "timeout"):
                        try:
                            await asyncio.Future()
                        except asyncio.CancelledError:
                            pass
                    yield Delta("Paris", 2 if case == "gap" else 0)

            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: Reader())
            await c.receive("input.text.append", text=PLAIN[0])
            async with asyncio.timeout(1):
                await first.wait()
                if case == "stop":
                    await s.stop()
                else:
                    await s.job
            success = case in ("no-screen", "held")
            assert not c.commands and not s.history and not s.current and not s.ring._waiters
            assert c.data("say") == ([{"text": "Paris"}] if success else [])
            assert c.data("task.updated")[-1]["state"] == ("done" if success else "stopped")
            assert "private provider detail" not in str(c.events)

    asyncio.run(run())
