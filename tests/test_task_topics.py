"""Only relevant examples should reach a Mac task's planner."""

import asyncio

import pytest

from letitcook.server.recall import Recall
from test_routines import app


@pytest.mark.parametrize(
    "query,similar,irrelevant",
    [
        ("声音响一点", "Raise volume", "声音文件格式"),
        ("聲音輕一點", "稍微把声音调低", "播放声音"),
        ("Set volume higher", "声音调高", "调低音量"),
        ("声音调低", "Lower the volume", "把屏幕亮度调低一点"),
        ("声音调大一点", "提高音量", "Lower the sound"),
        ("請調低聲音", "减少音量", "降低亮度"),
        ("Lower the sound", "把声音开小一点", "Record sound"),
        ("Turn up audio", "声音调高", "Edit the audio file"),
        ("Could you turn the audio up?", "Raise the volume", "Decrease volume"),
        ("Make it louder", "调整音量", "Open the calendar"),
        ("Make it dimmer", "调低亮度", "调高亮度"),
        ("上海天气", "查看上海天氣預報", "上海项目进度"),
        ("下调音量", "声音再调低一些", "调高音量"),
        ("上調音量", "提高音量", "调低音量"),
        ("上海项目进度", "查看上海項目", "上海天气"),
        ("明早昆明天气怎么样", "昆明的天氣", "昆明项目"),
        ("请让亮度高一点", "Raise brightness", "调低亮度"),
        ("声音再小点", "Lower the volume", "调高音量"),
        ("Would you please turn the sound up?", "声音调高一点好吗", "降低音量"),
        ("What is the weather in Boston?", "Boston weather", "Boston reservations"),
        ("杭州天气", "杭州天气如何", "杭州天气和发票"),
        ("Find my Seattle invoice", "Seattle invoices", "Seattle project"),
    ],
)
@pytest.mark.parametrize("recent", [False, True])
def test_a_verb_place_or_pronoun_alone_is_insufficient(query, similar, irrelevant, recent):
    def cases(titles):
        memory = Recall(dict(preferences=[], tasks=[] if recent else titles))
        history = [(t, "earlier result", True) for t in reversed(titles)] if recent else []
        return memory.select(query, history)

    assert cases([irrelevant]) == ("", [])
    expected = ("", [(similar, "earlier result", True)]) if recent else ("Earlier request: " + similar, [])
    assert cases([similar]) == cases([irrelevant, similar]) == expected


@pytest.mark.parametrize(
    "query",
    [
        "Check disk volume",
        "Show my highest sales volume",
        "Raise trading volume",
        "Can you not raise volume?",
        "Lower the brightness but don't lower the volume",
        "把亮度调低但别调低音量",
        "Look up the volume of a cube",
        "Lower the pitch of the sound",
        "搜索声音大点的游戏",
        "降低声音里的噪声",
        "音量调高再调低",
        "Lower case",
    ],
)
def test_incidental_audio_words_do_not_request_a_level_change(query):
    m = Recall(dict(preferences=[], tasks=["Lower the volume", "提高音量"]))
    assert m.select(query, []) == ("", [])


@pytest.mark.parametrize(
    "query", ["Make it louder then quieter", "Make it louder with the sound editor", "Make it brighter then dimmer"]
)
def test_a_conflicting_adjustment_is_not_a_followup(query):
    m = Recall(dict(preferences=[], tasks=[]))
    assert m.select(query, [("上海项目进度", "earlier result", True)]) == ("", [])


def test_an_explicit_adjustment_keeps_language_but_drops_a_conflicting_default():
    m = Recall(dict(preferences=["I prefer lower brightness", "我喜欢提高音量", "Reply in Chinese"], tasks=[]))
    assert m.select("声音调低", []) == ("Preference: Reply in Chinese", [])


def test_a_place_does_not_disclose_a_project_preference():
    m = Recall(dict(preferences=["我偏好上海项目管理工具", "I use Safari", "I like Boston restaurants"], tasks=[]))
    assert m.select("上海天气", []) == ("", [])
    assert m.select("Boston weather", []) == ("", [])
    assert m.select("在 Safari 查上海天气", []) == ("Preference: I use Safari", [])


def test_no_weak_examples_in_the_actual_planning_prompt(tmp_path, monkeypatch):
    from letitcook.providers.fake import FakeProvider

    async def run():
        async with app(tmp_path, monkeypatch) as sim:
            sim.session.owner = True
            service = FakeProvider(script=['done "fixture"\n'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: service)
            await sim.receive(
                "memory.set", preferences=["Reply in Chinese"], tasks=["上海项目进度", "杭州天气", "亮度调低"]
            )
            await sim.ask("上海天气")
            await sim.ask("声音调低")
            assert len(service.calls) == 2
            for call in service.calls:
                prompt = " ".join(m.content for m in call["messages"] if isinstance(m.content, str))
                assert "Reply in Chinese" in prompt
                assert "上海项目" not in prompt and "亮度" not in prompt and "杭州天气" not in prompt

    asyncio.run(run())
