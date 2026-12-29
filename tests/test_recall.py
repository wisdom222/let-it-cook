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


@pytest.mark.parametrize(
    "text",
    [
        "Dont remember this",
        "Please don’t save that",
        "do not store this",
        "Never record my address",
        "Please don’t keep in memory",
        "Do not recall my name",
        "Please don’t say that name",
        "请不要说出我的名字",
        "I don't want you to remember this",
        "Please avoid recording my voice",
        "Skip saving this",
        "Don't retain our conversation",
        "我不想让你记住这件事",
        "請不要保留我的資料",
        "这条不用存下来",
        "请跳过保存",
        "我喜欢深色模式，别记下来",
        "不要记录我的名字",
        "請別保存到記憶",
        "请别把这句话记住",
        "不要 記錄",
        "别存入记忆",
        "我叫小顾，do not remember我",
        "这个 don't save!",
    ],
)
def test_memory_opt_out_blocks_storage_and_access_to_earlier_turns(text):
    from letitcook.redact import retainable

    assert not retainable(text)
    memory = Recall(dict(preferences=["Reply in French", text], tasks=[text]))
    assert memory.preferences == ["Reply in French"] and not memory.task_terms
    assert memory.select(text, [("Open Notes", "done", True)]) == ("", [])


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
            s.memory = "legacy preferences"
            assert not s.recall("不要记录我的名字", guide=False)
            assert s.recall("日历", guide=False)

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
    "language",
    [
        "Reply in Italian",
        "Answer in Traditional Chinese",
        "請用繁體中文回答",
        "以后用英文回复。",
        "请用中文回复我",
        "Please reply in English",
        "以后请用中文回答",
        "I prefer replies in English.",
        "请以后用普通话回答",
        "我喜欢用英文回复",
        "以後請用繁體中文回答我",
    ],
)
def test_known_reply_languages_follow_users_across_topics(language):
    memory = Recall(dict(preferences=[language], tasks=[]))
    assert memory.select("Open Calendar", []) == ("Preference: " + language, [])


@pytest.mark.parametrize("name", ["Please call me Anne Marie", "My name is Jean-Luc", "请叫我小顾", "Call me 👩‍💻"])
def test_only_a_name_statement_can_answer_a_question_about_the_users_name(name):
    ambiguous = [
        "Call me next week",
        "Call me Friday",
        "My name is not Lee",
        "请叫我明早起床",
        "叫我记得带伞",
        "請叫我去開門",
        "Call me about lunch",
        "我的名字是小林，然后查查天气",
        "Call me Julia and open Calendar",
        "Call me Julia an open Calendar",
        "叫我小吴然后打开日历",
    ]
    m = Recall(dict(preferences=[*ambiguous, name], tasks=ambiguous))
    assert m.select("What is my name?", [])[0] == "Preference: " + name
    for query in ["Who is Julia?", "Check the calendar", "今天的天气", "打开日历", "Who is Lee?"]:
        assert m.select(query, []) == ("", [])


def test_questions_about_calls_do_not_retrieve_a_personal_name():
    memory = Recall(dict(preferences=["Call me Ari"], tasks=["Call me tomorrow"]))
    assert memory.select("Can you call me tomorrow?", [])[0] == "Earlier request: Call me tomorrow"
    assert memory.select("What should you call me?", [])[0] == "Preference: Call me Ari"


@pytest.mark.parametrize(
    "question",
    [
        "我的名字是什么",
        "你知道我的名字嗎",
        "我叫什麼名字？",
        "你应该怎么称呼我",
        "请问我的名字是啥？",
        "How should you address me?",
        "Do you remember my name?",
        "What's my name?",
    ],
)
def test_explicit_name_question_only_gets_the_current_preference(question):
    memory = Recall(dict(preferences=["请叫我小林", "I use Address Book"], tasks=["List names", "我叫了辆车"]))
    assert memory.select(question, [("我叫了一辆车", "done", True), ("What is my name?", "old", True)]) == (
        "Preference: 请叫我小林",
        [],
    )


@pytest.mark.parametrize(
    "phrase",
    [
        "我叫外卖",
        "我叫了辆车",
        "不要透露我的名字",
        "Do not tell them my name",
        "Remove my name from Mail",
        "Don't say how you should address me",
        "我叫你打开文件",
        "我叫他进来",
        "Call me a cab",
    ],
)
def test_incidental_and_negative_mentions_never_retrieve_names(phrase):
    m = Recall(dict(preferences=["Call me Lin"], tasks=["Remove my name from Mail", "我叫什么"]))
    assert m.select(phrase, [("What is my name?", "Lin", True)]) == ("", [])


def test_repeat_does_not_replace_its_subject_or_jump_over_a_withheld_task(monkeypatch):
    monkeypatch.setattr("letitcook.server.recall.time.time", lambda: 150)
    for first in ["Do it again", "再来一次", "Continue"]:
        m = Recall(dict(preferences=[], tasks=[first, "again", "Open Mail"], expires=[200, 200, 160]))
        assert m.select(first, []) == ("Earlier request: Open Mail", [])
        assert m.select("again", [("Explain calendar", "done", True)])[0] == ""
        assert m.select(first, [("Open Calendar", "done", True), ("我叫什么？", "林", True)]) == ("", [])
    for first in ["my password", "What is my name?", "type a private document"]:
        m = Recall(dict(preferences=[], tasks=[first, "Open Mail"]))
        assert m.select("continue", []) == ("", [])
    expired = Recall(dict(preferences=[], tasks=["again", "Open Mail", "Open Calendar"], expires=[200, 120, 200]))
    assert expired.select("continue", []) == ("", [])


def test_repeat_skips_repeat_turns_and_honors_a_gap():
    rows = [("Check weather", "dry", True), ("再来一次", "OK", True), ("Again", "OK", True)]
    memory = Recall(dict(preferences=[], tasks=["Export receipts"]))
    assert memory.select("Continue", rows) == ("", rows[:1])
    assert memory.select("然后呢？", rows) == ("", rows[:1])
    assert memory.select("again", rows, interrupted=True) == ("", [])
    assert memory.select("again", [], interrupted=True) == ("", [])


@pytest.mark.parametrize("mode", ["guide", "dry-run"])
def test_repeating_does_not_evict_or_refresh_the_previous_user_request(tmp_path, monkeypatch, mode):
    from test_routines import app

    async def run():
        async with app(tmp_path, monkeypatch, mode=mode) as sim:
            s = sim.session
            s.owner = True
            planner = FakeProvider(script='say "Clear skies."\ndone "ok"\n')
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            await sim.receive("memory.set", preferences=[], tasks=["Export receipts"])
            await sim.ask("Describe the weather")
            stored = s._history.copy()
            assert len(stored) == 1
            for repeat in ("再来一次", "again", "again", "繼續", "repeat it"):
                await sim.ask(repeat)
                prompt = planner.calls[-1]["messages"][-1].content
                assert "Describe the weather" in prompt and "Export receipts" not in prompt
                assert s._history == stored
            s._history[0] = (-5000, *stored[0][1:])
            assert not s.recall("again", mode == "guide")

    asyncio.run(run())


@pytest.mark.parametrize("gap", ["private", "instant", "decline", "external", "selection", "stop", "wrong mode"])
def test_a_gap_never_redirects_repeat_to_an_older_task(tmp_path, monkeypatch, gap):
    from test_routines import app

    async def run():
        async with app(tmp_path, monkeypatch) as sim:
            s = sim.session
            s.owner = True
            planner = FakeProvider(script='done "ok"\n')
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            await sim.receive("memory.set", preferences=[], tasks=["Export receipts"])
            await sim.ask("Describe the weather")
            assert "Describe the weather" in " ".join(s.recall("again", False))
            if gap == "selection":
                await sim.receive("selection.ask", text="What is this?", quote="A test")
                await s.job
            elif gap == "stop":
                await s.stop()
                sim.frame()
            elif gap == "wrong mode":
                s.modes.add("guide")
                await s.call("set_mode", mode="guide")
                await s.call("set_mode", mode="dry-run")
            elif gap == "instant":
                await sim.ask("next tab")
            elif gap == "external":
                await sim.ask("Check the calendar", replay=True)
            elif gap == "decline":
                await sim.ask("Don't remember this request")
            else:
                await sim.ask("Where is the password field?")
            for follow_up in ("again", "continue", "然后呢？", "Explain it"):
                assert s.recall(follow_up, False) == []
            await sim.ask("again")
            prompt = planner.calls[-1]["messages"][-1].content
            assert "Describe the weather" not in prompt and "Export receipts" not in prompt
            assert s.recall("again", False) == []
            await sim.ask("Summarize invoices")
            assert "Summarize invoices" in " ".join(s.recall("再来一次", False))

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["background", "drive"])
def test_acting_mode_requires_a_recent_user_subject_for_a_bare_repeat(tmp_path, monkeypatch, mode):
    from test_routines import app

    async def run():
        async with app(tmp_path, monkeypatch) as sim:
            s = sim.session
            s.owner = s.consent = True
            s.mode = mode
            s.modes.add(mode)
            await sim.receive("memory.set", preferences=["Call me Lee"], tasks=["Send invoice"])
            for title in [None, "Don't remember this", "What is my name?", "我的名字是什么", "Call me Lee"]:
                if title:
                    s._history = [(s.clock.now() + 60, 4102444800, mode, (title, "OK", True))]
                for repeat in ("Again", "再来一次", "照上次做"):
                    await sim.receive("input.text.append", text=repeat)
                    assert "full request" in sim.data("error")[-1]["message"]
                    assert not s.current and not sim.commands and not s.tasks.list()

    asyncio.run(run())


def test_only_shared_topic_words_justify_recall():
    m = Recall(
        dict(
            preferences=["我喜欢浅色模式", "我喜欢深色模式"],
            tasks=["查上周天气预报", "导出本周报表", "调整屏幕亮度", "Change microphone volume", "Find receipts"],
        )
    )
    for text in ["查一下上周的对话", "调整光标大小", "Change the font", "Change the light", "导出选中的行"]:
        assert m.select(text, []) == ("", [])
    assert m.select("调整音量", [])[0] == "Earlier request: Change microphone volume"
    assert m.select("提取上周報表", [])[0] == "Earlier request: 导出本周报表"
    assert m.select("Locate a receipt", [])[0] == "Earlier request: Find receipts"
    assert m.select("Dark mode settings", [])[0] == "Preference: 我喜欢深色模式"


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
            assert len(session.history) == 2
            for query in ["and then?", "然后呢？", "下一步呢", "what's next?"]:
                assert "Type in the field" in hints(query)
                assert "Calendar" not in hints(query)
            for request in ["Don't remember this request", "别记下来", "Please don't save this"]:
                record(request)
                assert not hints("and then?") and not hints("again") and len(session.history) == 2
            record("Secret", "not for later")
            record("Follow this", "Your password is private")
            record("App-generated task", key="other")
            # A new, explicit topic can still find a related turn. A pronoun
            # cannot jump over an unseen request to guess at an earlier one.
            assert len(session.history) == 2
            assert not hints("and then?") and not hints("again")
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


def test_matching_history_reuses_topics_but_cannot_turn_app_text_into_a_user_request():
    title = "How do I create a new invoice in Numbers?"
    m = Recall(dict(preferences=["I use Safari"], tasks=[title]))
    assert m.select("Open a new Safari tab", [(title, "ok", True)]) == ("Preference: I use Safari", [])
    assert m.select("Find my invoice", [(title, "app-only result", False)]) == ("Earlier request: " + title, [])
    assert m.select("Find my invoice", [(title, "ok", True)]) == ("", [(title, "ok", True)])
    for query in (
        "Please do not repeat that.",
        "Don't include the invoice",
        "Show the Safari password",
        "不要再做上次的操作",
    ):
        assert m.select(query, [(title, "ok", True)]) == ("", [])


def test_matching_chinese_dates_and_fillers_keeps_the_subject_intact():
    m = Recall(dict(preferences=["我习惯使用日历"], tasks=["帮我查一下上周天气"]))
    assert m.select("你能帮我查一下地铁吗", []) == ("", [])
    assert m.select("上週天氣怎麼樣", []) == ("Earlier request: 帮我查一下上周天气", [])
    assert m.select("本周日历", []) == ("Preference: 我习惯使用日历", [])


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
            s._history = [(s.clock.now() + 60, 4102444800, s.mode, ("List invoices", "reviewed earlier", True))]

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
            if change != "unchanged":
                assert not s.history  # no late answer can reintroduce a withdrawn source

    asyncio.run(run())


@pytest.mark.parametrize("source", ["preference", "task"])
@pytest.mark.parametrize("mode", ["dry-run", "guide"])
def test_answers_cannot_outlive_their_selected_sources(tmp_path, monkeypatch, source, mode):
    from test_routines import app

    async def run():
        async with app(tmp_path, monkeypatch, mode=mode) as sim:
            s = sim.session
            s.owner = True
            now = 1000
            monkeypatch.setattr("letitcook.server.recall.time.time", lambda: now)
            planner = FakeProvider(
                script=[f'say "{t}"\ndone "{t}"\n' for t in ("clear skies", "Maple", "Maple at noon")]
            )
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            data = dict(preferences=["My calendar uses Maple"], tasks=[], expires=[1020])
            if source == "task":
                data = dict(preferences=[], tasks=["Check Maple calendar"], expires=[1020])
            await sim.receive("memory.set", **data)
            await sim.ask("Describe the weather")
            await sim.ask("Show my calendar details")
            assert "Maple" in planner.calls[-1]["messages"][-1].content
            now = 1019
            await sim.ask("然后呢？")
            assert "Show my calendar details" in planner.calls[-1]["messages"][-1].content
            assert "然后呢" in " ".join(s.recall("Explain it", mode == "guide"))
            now = 1020
            assert not s.recall("Explain it", mode == "guide")
            assert not s.recall("Check calendar", mode == "guide")
            assert not any("Maple" in answer for _, answer, _ in s.history)
            if mode == "dry-run":
                assert "clear skies" in " ".join(s.recall("Weather forecast", False))
            planner.scripts.append('done "six receipts"\n')
            await sim.ask("Summarize receipts")
            assert s.history[-1][0] == "Summarize receipts"

    asyncio.run(run())


def test_unsent_candidates_never_shorten_a_reply_lifetime(monkeypatch):
    m = Recall(
        dict(preferences=["Reply in Italian", "I use Mail"], tasks=["Mail invoice", "Mail flyer"], expires=[9, 8, 7, 1])
    )
    monkeypatch.setattr("letitcook.server.recall.time.time", lambda: 0)
    text, _, until = m.lookup("Check Mail", [])
    assert until == 7 and "flyer" not in text
    assert m.lookup("Calendar details", [])[2] == 9


def test_guide_follow_ups_inherit_the_original_conversation_limit(tmp_path, monkeypatch):
    from letitcook.server.session import HISTORY_TTL_S
    from test_routines import app

    async def run():
        async with app(tmp_path, monkeypatch, mode="guide") as sim:
            s = sim.session
            planner = FakeProvider(script='say "The button is below the menu"\ndone "internal note"\n')
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            await sim.ask("Where is the calendar?")
            assert s.history == [("Where is the calendar?", "The button is below the menu", True)]
            s.clock.t0_mono -= HISTORY_TTL_S - 5
            await sim.ask("And then?")
            assert "Where is the calendar" in planner.calls[-1]["messages"][-1].content
            assert len(s.history) == 2
            s.clock.t0_mono -= 6
            assert not s.history
            await sim.ask("Then what?")
            assert "button is below" not in planner.calls[-1]["messages"][-1].content

    asyncio.run(run())


def test_stronger_task_matches_compete_across_sources_before_truncation(monkeypatch):
    now = 10
    monkeypatch.setattr("letitcook.server.recall.time.time", lambda: now)
    live = [("Paris weather", "first", True), ("PARIS weather", "latest", True), ("London weather", "rain", True)]
    m = Recall(dict(preferences=[], tasks=["Berlin weather", "Paris weather", "Dublin weather"], expires=[55, 50, 30]))
    assert m.lookup("Weather in Paris", live) == ("", live[1:2], float("inf"))
    assert m.lookup("Berlin weather today", live) == ("Earlier request: Berlin weather", [], 55)
    assert m.lookup("Weather in London and Dublin", live) == ("Earlier request: Dublin weather", live[2:], 30)
    assert m.select("Rome weather", live) == ("", [])
    now = 30
    assert m.select("Weather in Dublin", live) == ("", [])


def test_same_category_does_not_require_carrying_a_different_city_or_project():
    m = Recall(dict(preferences=["I use Safari"], tasks=["北京天气", "苏州天气", "南京日历", "徐州日历"]))
    assert m.select("南京天气", []) == ("", [])
    assert m.select("徐州的天氣", []) == ("", [])
    assert m.select("在 Safari 查看廣州天氣", [])[0] == "Preference: I use Safari"
    assert m.select("北京的天气和徐州日历", [])[0].splitlines() == [
        "Earlier request: 北京天气",
        "Earlier request: 徐州日历",
    ]


def test_a_privacy_instruction_past_the_query_budget_cannot_be_cut_off():
    m = Recall(dict(preferences=["Reply in English"], tasks=["Check invoices"]))
    assert m.select("Check invoice" + " detail" * 340 + " do not remember this", []) == ("", [])


@pytest.mark.parametrize(
    "record,other",
    [("上海天气", "查查苏州天气"), ("Denver weather", "Munich weather"), ("Maple budget", "Cedar budget")],
)
def test_even_a_single_task_must_match_the_named_subject(record, other):
    m = Recall(dict(preferences=[], tasks=[record]))
    assert m.select(other, []) == ("", [])
    assert m.select(other, [(record, "done", True)]) == ("", [])
