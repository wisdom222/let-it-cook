"""Only proof of a search can yield a reusable, argument-free pair of controls."""

import asyncio
import json

import pytest

from letitcook import instant
from letitcook.providers.fake import FakeProvider
from letitcook.tasks.routines import Routine
from test_protocol_spec import envelope
from test_routine_steps import BUTTON, FIELD, search, table
from test_routines import app
from test_search_result import status

TITLE = "Search (term hidden)"
QUERIES = [
    ("Search", "Swift UI"),
    ("Search", "M4 Mac mini"),
    ("搜索", "iPhone 17 价格"),
    ("搜尋", "iPhone 17 價格"),
]


def plan(label="Search"):
    return dict(
        request=TITLE,
        target="FixtureApp",
        steps=[
            dict(action="type", role="AXTextField", label=label, parameter="query"),
            dict(action="press", role="AXButton", label=label),
        ],
    )


def request(label, term):
    if label == "Search":
        return f'Type "{term}" into the search field, then press Search button.'
    if label == "搜索":
        return f"在搜索框输入「{term}」，然后点击搜索按钮。"
    return f"在搜尋框輸入「{term}」，然後點擊搜尋按鈕。"


def prepare(c, label, term):
    s = c.session
    s.owner = True
    s.capabilities.add("routines.query")
    field, button = dict(FIELD, placeholder=label), dict(BUTTON, title=label)
    c.frame(field, button)
    c.after = lambda client: client.typed(dict(field, n=6, value=term), dict(button, n=8))


def check_private(c, *terms):
    s = c.session
    assert not s.history
    rows = c.data("task.updated")
    assert rows and all(r["title"] == TITLE for r in rows)
    for text in [
        json.dumps(rows, ensure_ascii=False),
        str(s.tasks.list()),
        str(s.acted),
        str(s.action_times),
        s.telemetry.path.read_text(),
    ]:
        for term in terms:
            assert term not in text and json.dumps(term)[1:-1] not in text


@pytest.mark.parametrize("label,term", QUERIES)
@pytest.mark.parametrize("path", ["direct", "review", "simulate"])
def test_reuse_only_the_controls(tmp_path, monkeypatch, path, label, term):
    async def run():
        async with app(tmp_path, monkeypatch, mode="dry-run" if path == "simulate" else "background") as c:
            prepare(c, label, term)
            s = c.session
            if path == "direct":
                result = await c.ask(request(label, term))
                assert result.get("routine") == plan(label) and result["origin"] == "user"
            else:
                await c.register(plan(label))
                if path == "simulate":
                    c.after = None
                result = await c.ask(routine_only=True, search_term=term)
                assert "routine" not in result and result["origin"] == "model" and not s.routines
                with pytest.raises(ValueError):
                    await c.receive("input.text.append", text="run weekly report", routine_only=True, search_term=term)
            assert result["outcome"] == "completed"
            assert c.lines == [f'type #1 "{term}"', "press #2" if path == "simulate" else "press #8"]
            check_private(c, term)
            with pytest.raises(ValueError):
                await c.receive("task.activate", task_id=result["task_id"])
            with pytest.raises(ValueError):
                await c.receive("input.text.append", text=TITLE, replay=True)

    asyncio.run(run())


@pytest.mark.parametrize("case", ["empty", "failed", "unverified", "wrong", "swapped", "interrupted"])
@pytest.mark.parametrize("review", [False, True])
def test_verified_results_control_learning_and_failure(tmp_path, monkeypatch, case, review):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            term = "M4 Mac mini"
            prepare(c, "Search", term)
            s = c.session
            s.cfg.app_response_timeout_s = 0.05
            typed = dict(FIELD, value="other" if case == "wrong" else term)

            def wrote(client):
                client.frame(typed, dict(BUTTON, title="Other") if case == "swapped" else BUTTON)
                if case == "interrupted":
                    return lambda peer: peer.blocked.set()
                text = {"empty": "No results", "failed": "Search failed"}.get(case, "Loading")
                return lambda peer: peer.frame(typed, BUTTON, status(text))

            c.after = wrote
            if review:
                await c.register(plan())
                await c.receive("input.text.append", text="run weekly report", routine_only=True, search_term=term)
            else:
                await c.receive("input.text.append", text=request("Search", term))
            if case == "interrupted":
                await c.blocked.wait()
                await s.stop()
            else:
                await s.job
            done = c.data("task.updated")[-1]
            assert done["outcome"] == {"empty": "completed", "unverified": "unverified"}.get(case, "stopped")
            assert ("routine" in done) == (case == "empty" and not review)
            assert len(c.lines) == (1 if case in ("wrong", "swapped") else 2)
            check_private(c, term)

    asyncio.run(asyncio.wait_for(run(), 2))


@pytest.mark.parametrize("label", ["搜索", "搜尋", "Search"])
@pytest.mark.parametrize("reason", ["stale_target", "search_press_failed"])
def test_a_filled_field_and_an_uncertain_submission_are_different(tmp_path, monkeypatch, label, reason):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            term = "Maple"
            prepare(c, label, term)
            after = c.after

            def write(client):
                after(client)
                return lambda app: setattr(app, "reply", dict(ok=False, error=reason))

            c.after = write
            result = await c.ask(request(label, term))
            assert len(c.lines) == 2 and result["state"] == "stopped" and "routine" not in result
            check_private(c, term)
            message = c.data("error")[-1]["message"]
            assert term not in message and "Typing" not in message
            if reason == "stale_target":
                assert result["outcome"] == "stopped"
                assert ("not submitted" if label.isascii() else "未提交") in message
            else:
                assert result["outcome"] == "unverified" and "may have gone through" in message

    asyncio.run(run())


@pytest.mark.parametrize("case", ["disabled", "untrusted", "old", "screen", "dry", "sensitive", "other"])
def test_no_inferred_authority(tmp_path, monkeypatch, case):
    async def run():
        async with app(
            tmp_path, monkeypatch, mode="dry-run" if case == "dry" else "background", enabled=case != "disabled"
        ) as c:
            term = "token 17" if case == "sensitive" else "Swift UI"
            prepare(c, "Search", term)
            s = c.session
            if case == "untrusted":
                s.owner = False
            if case == "old":
                s.capabilities.remove("routines.query")
            if case == "screen":
                s.capture_mode = "screen"
            if case == "dry":
                c.after = None
            if case == "other":
                text = request("Search", term)
                s.start_instant(text, instant.named(text, s.current_table()), user=False)
                await s.job
                result = c.data("task.updated")[-1]
            else:
                result = await c.ask(request("Search", term))
            assert "routine" not in result
            if case == "sensitive":
                check_private(c, term)

    asyncio.run(run())


@pytest.mark.parametrize(
    "invalid",
    [
        "",
        "a",
        " Hi",
        "Hi  Go",
        "出门 ",
        "one\ntwo",
        'one"two',
        "42",
        "X 1",
        "hi 12 34",
        "Maple\u202e",
        "验证码 19",
        "password",
        "API key",
        "pin 12",
        "OTP 12",
        "CVV 123",
        "my PIN123",
        "安全码",
        "one time code",
        "SSN 123",
        "OTP123",
        "pin123",
        "aizaPrivate",
        "P a s s w o r d",
        "T ok en",
        "pay 11",
        "pass key",
        "信用卡 12",
        "账号 27",
        "token",
        "delete all",
        "ＡＢ",
        "a" * 41,
    ],
)
def test_invalid_query_consumes_the_approval_before_dispatch(tmp_path, monkeypatch, invalid):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            prepare(c, "Search", invalid)
            await c.register(plan())
            with pytest.raises(ValueError):
                await c.session.receive(
                    json.dumps(
                        envelope(
                            "input.text.append", dict(text="run weekly report", routine_only=True, search_term=invalid)
                        )
                    )
                )
            assert not c.lines and not c.session.routines and not c.session.job

    asyncio.run(run())


@pytest.mark.parametrize(
    "case", ["term", "verb", "extra", "role", "button", "label", "position", "request", "both", "missing"]
)
def test_the_parameter_is_not_an_action_language(case):
    doc = plan()
    field, button = doc["steps"]
    if case == "term":
        doc["query"] = "hello"
    elif case == "verb":
        field["action"] = "press"
    elif case == "extra":
        doc["steps"].append(button)
    elif case == "role":
        field["role"] = "AXTextArea"
    elif case == "button":
        button["label"] = "Send"
    elif case == "label":
        field["label"] = button["label"] = "Search now"
    elif case == "position":
        doc["steps"].reverse()
    elif case == "request":
        doc["request"] = "Search for Hello"
    elif case == "both":
        field["word"] = 1
    else:
        del field["parameter"]
    with pytest.raises(ValueError):
        Routine.read(doc)


@pytest.mark.parametrize(
    "case", ["legacy", "optional", "untrusted", "disabled", "guide", "screen", "target", "extra", "absent"]
)
def test_only_an_explicit_private_review_can_bind_the_query(tmp_path, monkeypatch, case):
    async def run():
        async with app(tmp_path, monkeypatch, mode="guide" if case == "guide" else "background") as c:
            prepare(c, "Search", "Swift UI")
            s = c.session
            doc = search().candidate("done").payload() if case == "legacy" else plan()
            if case == "target":
                doc["target"] = "Other"
            await c.register(doc)
            if case == "untrusted":
                s.owner = False
            if case == "disabled":
                s.capabilities.remove("routines.query")
            if case == "screen":
                s.capture_mode = "screen"
            data = dict(text="run weekly report", routine_only=case != "optional")
            if case != "absent":
                data["search_term"] = "Swift UI"
            if case == "extra":
                data["pointer"] = dict(x=1, y=2)
            with pytest.raises(ValueError):
                await c.session.receive(json.dumps(envelope("input.text.append", data)))
            assert not c.lines and not s.job and not s.routines

    asyncio.run(run())


def test_planner_claims_cannot_create_search_proof(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            prepare(c, "Search", "Maple")
            c.after = None
            planner = FakeProvider(script=['type #1 "Maple"\npress #2\ndone "searched"\n'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            result = await c.ask("Look up Maple")
            assert planner.calls and "routine" not in result

    asyncio.run(run())


@pytest.mark.parametrize("label,term", QUERIES + [("Search", "Maple"), ("搜索", "天气"), ("搜尋", "食譜")])
@pytest.mark.parametrize("speech", [True, False])
def test_short_search_requires_the_literal_and_both_controls(tmp_path, monkeypatch, speech, label, term):
    from test_point_and_name import VOICE

    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            prepare(c, label, term)
            s = c.session
            literal = f'"{term}"' if label == "Search" else f"「{term}」"
            text = ("search for " if label == "Search" else label) + literal
            if speech:
                s.cfg.stt = "fake:" + text
                await s.listen(VOICE)
                assert c.data("confirm.request")[0]["summary"] == f"Search for “{term}”"
                await s.job
                result = c.data("task.updated")[-1]
            else:
                result = await c.ask(text)
            assert result.get("routine") == plan(label)
            assert c.lines == [f'type #1 "{term}"', "press #8"]
            check_private(c, term)

    asyncio.run(run())


@pytest.mark.parametrize(
    "text",
    [
        "search for Maple",
        "search for Swift UI",
        "搜索天气",
        "搜索天气并保存结果",
        "搜索日历之后截图",
        "搜尋天氣複製它",
        'Search for "Swift" and "UI"',
        'Search for "Swift UI" and open the first result',
        'do not search for "Swift UI"',
        'search for "Swift UI" later',
        'search for "M4 Mac mini". Cancel that',
        "搜索 价格然后点击购买",
        "搜索天气并且打开日历",
        "搜索天气再点确定",
        "搜索天气不对北京",
        "搜索「天气」然后按回车",
        "搜索天气不要提交",
        "搜索天气别打开",
        "搜索天气取消",
        "Search for this",
        "Search for it",
        'search for "cancel',
        "搜尋「天氣」或「購買」",
    ],
)
def test_compound_partial_and_private_searches_never_get_a_new_shortcut(text):
    field, button = dict(FIELD), dict(BUTTON)
    for label in ["Search", "搜索", "搜尋"]:
        live = table(dict(field, placeholder=label), dict(button, title=label))
        assert instant.named(text, live, short=True) is None


@pytest.mark.parametrize(
    "case",
    ["ambiguous", "lookalike", "wrong_role", "nonempty", "dialog", "missing", "disabled", "partial", "same_name"],
)
def test_bound_search_requires_the_reviewed_controls_before_any_input(tmp_path, monkeypatch, case):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            term = "iPhone 17 价格"
            prepare(c, "Search", term)
            s = c.session
            changes = {
                "lookalike": dict(placeholder="search"),
                "wrong_role": dict(role="AXSearchField"),
                "nonempty": dict(value="old"),
                "dialog": dict(dialog="Warning"),
                "disabled": dict(enabled=False),
                "partial": dict(inexact=True),
            }
            field = dict(FIELD, **changes.get(case, {}))
            button = dict(BUTTON, title="Something else") if case == "missing" else BUTTON
            other = (
                [dict(FIELD, n=3, y=45)]
                if case == "ambiguous"
                else [dict(BUTTON, n=3, y=45, title="search")]
                if case == "same_name"
                else []
            )
            c.frame(field, button, *other)
            await c.register(plan())
            result = await c.ask(routine_only=True, search_term=term)
            assert result["state"] == "stopped" and result["origin"] == "model" and not c.lines and not s.routines
            check_private(c, term)

    asyncio.run(run())


@pytest.mark.parametrize("case", ["missing", "credential", "dialog", "ambiguous", "old", "expired", "extra", "live"])
def test_no_handoff_for_a_recognized_unavailable_or_sensitive_query(tmp_path, monkeypatch, case):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            term = "OTP123" if case == "credential" else "M4 Mac mini"
            prepare(c, "Search", term)
            s = c.session
            req = dict(text=f'Search for "{term}"')
            if case == "missing":
                c.frame(FIELD)
            if case == "dialog":
                c.frame(FIELD, dict(BUTTON, dialog="Other"))
            if case == "ambiguous":
                c.frame(FIELD, BUTTON, dict(BUTTON, n=3, y=50))
            if case == "old":
                s.clock.t0_mono -= 2
            if case in ("expired", "extra", "live"):
                await c.register(plan())
                req = dict(text="run weekly report", routine_only=True, search_term=term)
                if case == "expired":
                    s.clock.t0_mono -= 65
                    c.frame(FIELD, BUTTON)
                if case == "extra":
                    req["replay"] = False
                if case == "live":
                    s.live = object()
            try:
                with pytest.raises(ValueError):
                    await s.receive(json.dumps(envelope("input.text.append", req)))
            finally:
                s.live = None
            assert not c.data("task.updated") and not c.lines and not s.job and not s.routines

    asyncio.run(run())


@pytest.mark.parametrize("term", ["", "a", "好", "a" * 41, "词" * 600, "one\ntwo", "user PIN 12", "密码", "123456"])
def test_invalid_quoted_terms_do_not_turn_into_planner_requests(tmp_path, monkeypatch, term):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            prepare(c, "搜索", term)
            for text in (f'Please search for "{term}".', f"请搜索「{term}」"):
                with pytest.raises(instant.InstantError):
                    await c.session.start(text, user=True)
                with pytest.raises(instant.InstantError):
                    instant.spoken_search(text, short=True)
            assert not c.lines and not c.session.job

    asyncio.run(run())


@pytest.mark.parametrize(
    "case", ["old", "live", "opening", "unverified", "screen", "unknown", "malformed", "replacement", "stop"]
)
def test_registration_requires_consent_and_a_single_matching_attempt(tmp_path, monkeypatch, case):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            prepare(c, "Search", "Maple")
            s = c.session
            if case == "old":
                s.capabilities.remove("routines.query")
            if case == "live":
                s.live = object()
            if case == "opening":
                s._opening = object()
            if case == "unverified":
                s.owner = False
            if case == "screen":
                s.capture_mode = "screen"
            try:
                if case in ("unknown", "malformed", "replacement", "stop"):
                    await c.register(plan())
                    if case == "stop":
                        await s.stop()
                    elif case == "replacement":
                        with pytest.raises(ValueError):
                            await s.receive(json.dumps(envelope("routines.set", dict(routines=[{}]))))
                    else:
                        data = dict(text="run other", routine_only=True, search_term="Maple")
                        if case == "malformed":
                            data.update(replay="yes")
                        with pytest.raises(ValueError):
                            await s.receive(json.dumps(envelope("input.text.append", data)))
                else:
                    with pytest.raises(ValueError):
                        await c.register(plan())
            finally:
                s.live = None
                s._opening = None
            assert not c.lines and not s.job and not s.routines and not s.query_review

    asyncio.run(run())


@pytest.mark.parametrize("case", ["approve", "cancel", "switched", "secret"])
def test_short_spoken_drive_search_edits_stay_in_the_review(tmp_path, monkeypatch, case):
    from test_point_and_name import VOICE

    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            new = "OTP 12" if case == "secret" else "M4 Mac mini"
            prepare(c, "搜索", new)
            s = c.session
            s.mode, s.modes, s.consent = "drive", {"drive"}, True
            s.state["frontmost_app"] = s.target_app
            s.capabilities.add("search.edit")
            s.cfg.stt = "fake:搜索「M4 Max mini」"
            c.approve = None
            s.transcription = asyncio.create_task(s.listen(VOICE))
            await c.blocked.wait()
            (first,) = c.data("confirm.request")
            c.blocked.clear()
            await c.receive("confirm.reply", confirm_id=first["confirm_id"], approved=False, correction=new)
            if case != "secret":
                await c.blocked.wait()
                second = c.data("confirm.request")[1]
                assert second["confirm_id"] != first["confirm_id"] and second["summary"] == f"Search for “{new}”"
                if case == "switched":
                    s.state["frontmost_app"] = "Other"
                await c.receive("confirm.reply", confirm_id=second["confirm_id"], approved=case != "cancel")
            await s.transcription
            if case == "approve":
                await s.job
                assert c.lines == [f'type #1 "{new}"', "press #8"]
                assert c.data("task.updated")[-1]["routine"] == plan("搜索")
                check_private(c, new, first["search_term"])
            else:
                assert not s.job and not c.lines and not c.data("task.updated") and c.data("error")

    asyncio.run(asyncio.wait_for(run(), 2))


@pytest.mark.parametrize("kind", ["exception", "reply"])
def test_unexpected_error_does_not_copy_a_search_into_history(tmp_path, monkeypatch, kind):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            term = "M4 Mac mini"
            prepare(c, "Search", term)

            async def fail(*args):
                raise RuntimeError(f"cannot handle {term}")

            if kind == "exception":
                c.session.after_typing = fail
            else:
                c.reply = dict(ok=False, error=f"rejected {term}")
            assert (await c.ask(request("Search", term)))["state"] == "stopped"
            check_private(c, term)
            assert term not in str(c.data("error"))

    asyncio.run(run())
