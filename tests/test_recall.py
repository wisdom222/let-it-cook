"""No real personal data or network access."""

import asyncio
import json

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


@pytest.mark.parametrize("text", ["My API    key", "Do   not remember Notes", "My verification   code"])
def test_spacing_cannot_turn_a_private_request_into_personal_memory(text):
    from letitcook.redact import retainable

    assert not retainable(text)
    assert not retainable(text.replace("  ", "\t"))
    assert Recall(dict(preferences=[text], tasks=[])).preferences == []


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


def test_long_lived_sessions_apply_each_deadline_at_retrieval(monkeypatch):
    memory = Recall(
        dict(preferences=["I use Mail", "I like calendars"], tasks=["Check calendar"], expires=[300, 200, 100])
    )
    monkeypatch.setattr("letitcook.server.recall.time.time", lambda: 99.5)
    assert memory.select("日历", [])[0].splitlines() == [
        "Preference: I like calendars",
        "Earlier request: Check calendar",
    ]
    monkeypatch.setattr("letitcook.server.recall.time.time", lambda: 100)
    assert memory.select("日历", []) == ("Preference: I like calendars", [])
    monkeypatch.setattr("letitcook.server.recall.time.time", lambda: 201)
    assert memory.select("日历", []) == ("", [])
    assert memory.select("郵件", []) == ("Preference: I use Mail", [])


@pytest.mark.parametrize("expires", [None, True, {}, [], [0.1], [-1], [False], ["0"], [2**53], [1, 1], [0] * 25])
def test_bad_deadlines_do_not_change_the_index(expires):
    with pytest.raises(ValueError):
        Recall(dict(preferences=["I use Firefox"], tasks=[], expires=expires))


@pytest.mark.parametrize(
    "query",
    [
        "Call me Casey",
        "Always respond in Spanish",
        "以后用中文回答",
        "I prefer dark mode",
        "请记住我常用日历",
        "Forget my name",
    ],
)
def test_preference_changes_leave_old_answers_and_preferences_out(query):
    memory = Recall(dict(preferences=["Call me Drew", "Reply in French", "I prefer light mode"], tasks=["打开日历"]))
    assert memory.select(query, [("What is my name?", "Drew", True)]) == ("", [])


def test_incidental_pronouns_do_not_expose_other_tasks_or_answers():
    memory = Recall(dict(preferences=["Call me Noor"], tasks=["Prepare receipts"]))
    previous = [("Check receipts", "confirmed", True), ("Call me Noor", "done", True)]
    for query in ("Is it snowing?", "Help me use Let it Cook", "Open that folder", "Call the office"):
        assert memory.select(query, previous) == ("", [])
    assert memory.select("Explain it", previous) == ("", previous[:1])
    assert memory.select("continue", previous) == ("", previous[:1])
    assert memory.select("Change a file name", [("What is my name?", "Noor", True)]) == ("", [])


@pytest.mark.parametrize("text", ["請記住我的密碼", "輸入內容", "API-key hello", "記住驗證碼", "passphrase for Mail"])
def test_forbidden_text_keeps_its_deadline_slot(text, monkeypatch):
    memory = Recall(dict(preferences=[text, "I use Mail"], tasks=[], expires=[100, 200]))
    monkeypatch.setattr("letitcook.server.recall.time.time", lambda: 150)
    assert memory.select("Check Mail", []) == ("Preference: I use Mail", [])


def test_scoped_preference_reaches_the_planner_only_until_expiry():
    async def run():
        async with client() as (_, session):

            async def apply(**data):
                await session.receive(json.dumps({"type": "memory.set", "data": data}))

            await apply(preferences=["I use Mail"], tasks=[], expires=[1])
            assert not any("I use Mail" in h for h in session.brain(planning=True, query="Check Mail").hints)
            await apply(preferences=["I use Mail"], tasks=[], expires=[4102444800])
            assert any("I use Mail" in h for h in session.brain(planning=True, query="Check Mail").hints)
            await apply(text="")
            assert not any("I use Mail" in h for h in session.brain(planning=True, query="Check Mail").hints)

    asyncio.run(run())


@pytest.mark.parametrize("task", ["Reply in this thread", "Answer in Slack", "用邮件回复", "用電話回覆"])
def test_reply_destinations_never_apply_globally(task):
    memory = Recall(dict(preferences=[task], tasks=[]))
    assert memory.select("Open Calendar", []) == ("", [])


@pytest.mark.parametrize(
    "language", ["Reply in Italian", "Answer in Traditional Chinese", "請用繁體中文回答", "以后用英文回复。"]
)
def test_known_reply_languages_follow_users_across_topics(language):
    memory = Recall(dict(preferences=[language], tasks=[]))
    assert memory.select("Open Calendar", []) == ("Preference: " + language, [])


def test_questions_about_calls_do_not_retrieve_a_personal_name():
    memory = Recall(dict(preferences=["Call me Ari"], tasks=["Call me tomorrow"]))
    assert memory.select("Can you call me tomorrow?", [])[0] == "Earlier request: Call me tomorrow"
    assert memory.select("What should you call me?", [])[0] == "Preference: Call me Ari"


def test_guide_follows_up_without_leaking_other_topics_or_crossing_modes():
    from types import SimpleNamespace

    async def run():
        async with client() as (_, session):
            session.mode = "guide"
            session.user_tasks.add("mine")

            def record(title, result="ok", key="mine"):
                session.remember(SimpleNamespace(id=key, title=title), result)

            def hints(query):
                return " ".join(session.brain(planning=True, query=query).private_hints)

            record("Old request")
            record("Calendar shortcuts")
            record("How do I search?", "Type in the field")
            record("Don't remember this request")
            record("Secret", "not for later")
            record("Follow this", "Your password is private")
            record("App-generated task", key="other")
            assert len(session.history) == 2
            for query in ["and then?", "然后呢？", "下一步呢", "what's next?"]:
                assert "Type in the field" in hints(query)
                assert "Calendar" not in hints(query)
            assert "Calendar shortcuts" in hints("Check my calendar")
            assert not hints("Show the weather")
            assert not session.brain().private_hints
            await session.receive(json.dumps({"type": "memory.set", "data": {"text": ""}}))
            assert not hints("and then?")
            record("Other question")
            session.mode = "dry-run"
            assert not hints("and then?")
            session.mode = "guide"
            assert not hints("and then?")

    asyncio.run(run())


def test_index_checks_secrets_once_per_snapshot_and_never_reuses_them(monkeypatch):
    checks = []

    def configured():
        checks.append(1)
        return ["Blue Moon" if len(checks) == 1 else "Rose Garden"]

    monkeypatch.setattr("letitcook.redact.configured_secrets", configured)
    data = dict(preferences=["I use Blue Moon", "I use Rose Garden"], tasks=["Look up Rose Garden", "Check Blue Moon"])
    first = Recall(data)
    assert first.preferences == ["I use Rose Garden"] and first.select("Blue Moon", []) == ("", [])
    second = Recall(data)
    assert second.preferences == ["I use Blue Moon"] and second.select("Rose Garden", []) == ("", [])
    assert len(checks) == 2


@pytest.mark.parametrize("clear", [True, False])
def test_clearing_or_correcting_while_a_reply_is_in_flight_forgets_the_late_result(monkeypatch, clear):
    monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: FakeProvider(script='done "ok"\n'))

    async def run():
        async with client() as (ws, session):
            await send(ws, "memory.set", preferences=["Reply in English"], tasks=[])
            await send(ws, "input.text.append", text="Explain calendar reminders")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            if clear:
                await send(ws, "memory.set", text="")
            await send(ws, "memory.set", preferences=[] if clear else ["以后用中文回答"], tasks=[])
            await ack(ws, c)
            await until(ws, "task.updated", state="done")
            assert session.history == []
            await send(ws, "input.text.append", text="Explain weather alerts")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await until(ws, "task.updated", state="done", title="Explain weather alerts")
            assert [turn[0] for turn in session.history] == ["Explain weather alerts"]

    asyncio.run(run())


@pytest.mark.parametrize("change", ["clear", "correct", "expire", "legacy", "restart", "unchanged"])
def test_planner_rechecks_personal_context_between_turns(tmp_path, monkeypatch, change):
    from test_routines import app

    async def run():
        async with app(tmp_path, monkeypatch) as sim:
            s = sim.session
            s.owner = True
            seen = []
            now = 1000
            monkeypatch.setattr("letitcook.server.recall.time.time", lambda: now)
            await sim.receive(
                "memory.set", preferences=["Reply in French"], tasks=["Review invoices"], expires=[1050] * 2
            )
            s._history = [(s.clock.now(), s.mode, "List invoices", "reviewed earlier", True)]

            class Planner(FakeProvider):
                async def stream(self, messages, **kwargs):
                    nonlocal now
                    seen.append(messages[-1].content)
                    if len(seen) == 1:
                        if change == "clear":
                            await sim.receive("memory.set", text="")
                        elif change == "correct":
                            await sim.receive("memory.set", preferences=["Reply in Polish"], tasks=[])
                        elif change == "legacy":
                            await sim.receive("memory.set", text="Reply in Polish")
                        elif change == "restart":
                            await sim.receive("memory.set", text="")
                            await sim.receive("memory.set", preferences=["Reply in French"], tasks=[])
                        elif change == "expire":
                            now = 1050
                            s._history[0] = (-5000, *s._history[0][1:])
                        yield "inspect 0 0 24 20\n"
                    else:
                        yield 'done "ok"\n'

            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: Planner())
            result = await sim.ask("Summarize invoices")
            assert result["state"] == "done" and len(seen) == 2
            log = s.telemetry.path.read_text()
            turns = [e["context"] for e in map(json.loads, log.splitlines()) if e["type"] == "turn"]
            assert len(turns) == 2 and all("Summarize invoices" in c for c in turns)
            for text in ("French", "Review invoices", "reviewed earlier"):
                assert text in seen[0] and text not in log
                assert (text in seen[1]) == (change == "unchanged")
            assert "Polish" not in seen[1]  # only a new request can pick up a new preference

    asyncio.run(run())
