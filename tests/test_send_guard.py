"""Real command order with a synthetic Mac. No messages are sent."""

import asyncio

import pytest

from letitcook.providers.fake import FakeProvider
from test_routines import FIELD, SEND, app

CHAT = dict(FIELD, role="AXTextArea", placeholder="Message")
SEARCH = dict(FIELD, role="AXSearchField")
BODY = dict(CHAT, placeholder="Message Body")


async def exercise(
    tmp_path,
    monkeypatch,
    turns,
    *,
    field=CHAT,
    button=SEND,
    task="reply to the message",
    target="Messages",
    approve=False,
    prompts=False,
    after=None,
):
    async with app(tmp_path, monkeypatch, mode="background") as client:
        client.frame(field, button)
        session = client.session
        session.target_app = target
        session.confirmations = prompts
        client.approve = approve
        client.after = after
        brain = session.brain(model=FakeProvider(script=turns))
        brain.cfg.early_done_threshold = None
        brain.cfg.app_response_timeout_s = 0.001
        brain.cfg.max_turns = len(turns)
        result = await brain.run(task)
        return result, client.lines, [c["summary"] for c in client.data("confirm.request")]


@pytest.mark.parametrize(
    "second", ["press enter", "press cmd+return", "hold return", "press #3", "click 101 67", 'type #1 "two\\n"']
)
@pytest.mark.parametrize("split", [False, True])
def test_another_send_needs_approval_even_if_ordinary_prompts_are_off(tmp_path, monkeypatch, second, split):
    a = 'type #1 "one"\npress return\n'
    b = 'type #1 "two"\n' + second + '\npress tab\ndone "sent"\n'
    turns = [a, b] if split else [a + b]
    result, lines, asked = asyncio.run(exercise(tmp_path, monkeypatch, turns))
    assert lines == ['type #1 "one"', "press return", 'type #1 "two"']
    assert result.status == "stopped" and "send" in result.summary.lower()
    assert len(asked) == 1 and "again" in asked[0].lower()


@pytest.mark.parametrize("prompts", [False, True])
@pytest.mark.parametrize("name", ["Send", "发送", "傳送", "Send message", "Send email"])
def test_each_yes_approves_one_send_with_no_extra_prompt(tmp_path, monkeypatch, name, prompts):
    turns = ["press #3\nclick 101 67\npress #3\n"]
    result, lines, asked = asyncio.run(
        exercise(
            tmp_path,
            monkeypatch,
            turns,
            button=dict(SEND, title=name),
            task="finish",
            target="Safari",
            approve=True,
            prompts=prompts,
        )
    )
    assert lines == turns[0].splitlines()
    assert sum("again" in q.lower() for q in asked) == 2
    assert len(asked) <= 2 + int(prompts)


@pytest.mark.parametrize(
    ("target", "field", "task"),
    [
        ("Mail", BODY, "send a reply"),
        ("Safari", BODY, "reply by email"),
        ("TextEdit", CHAT | {"placeholder": "Document"}, "write a letter"),
        ("Notes", FIELD, "write a note"),
        ("Messages", SEARCH, "reply to a message"),
        ("Safari", SEARCH, "search"),
        ("Safari", dict(FIELD, id="urlbar-input"), "find a message"),
    ],
)
def test_plain_returns_during_editing_or_search_do_not_count_as_messages(tmp_path, monkeypatch, target, field, task):
    lines = ['type #1 "abc"', "press return", 'type #1 "def"', "press return", "press #3"]
    _, sent, asked = asyncio.run(
        exercise(tmp_path, monkeypatch, ["\n".join(lines) + "\n"], target=target, field=field, task=task)
    )
    assert not asked and sent == lines


@pytest.mark.parametrize(
    "first", ["press cmd+shift+d", "hold cmd\nhold shift\npress d\nrelease all", "press cmd+return"]
)
def test_mac_mail_shortcut_then_send_button(tmp_path, monkeypatch, first):
    lines = ['type #1 "hello"', *first.splitlines()]
    _, sent, asked = asyncio.run(
        exercise(
            tmp_path, monkeypatch, ["\n".join(lines) + "\npress #3\n"], target="Mail", field=BODY, task="send email"
        )
    )
    assert sent == lines and len(asked) == 1 and "again" in asked[0].lower()


@pytest.mark.parametrize("field", [CHAT, dict(FIELD, placeholder="发消息"), dict(FIELD, placeholder="Reply")])
@pytest.mark.parametrize("action", ["press #3", "click 101 67", "click 2 90"])
def test_message_then_unlabelled_icon(tmp_path, monkeypatch, field, action):
    lines = ['type #1 "hi"', action, 'type #1 "bye"']
    _, sent, asked = asyncio.run(
        exercise(
            tmp_path, monkeypatch, ["\n".join(lines) + "\npress return\n"], field=field, button=dict(SEND, title="")
        )
    )
    assert sent == lines and len(asked) == 1


@pytest.mark.parametrize("task", ["发消息给小明", "回覆訊息", "send a message", "text Kim", "answer them in the chat"])
def test_leaving_search_for_an_unlabelled_composer(tmp_path, monkeypatch, task):
    lines = ['type #1 "query"', "press return", 'type "one"', "press return", 'type "two"']
    _, sent, asked = asyncio.run(
        exercise(
            tmp_path,
            monkeypatch,
            ["\n".join(lines) + "\npress return\n"],
            field=SEARCH,
            target="A Browser",
            task=task,
            approve=True,
        )
    )
    assert sent == lines + ["press return"]
    assert len(asked) == 2 and "unknown" in asked[0] and "again" in asked[1].lower()


@pytest.mark.parametrize("action", ["double 101 67", "click 101 67 left x3"])
def test_multiple_send_clicks_in_one_command_need_review(tmp_path, monkeypatch, action):
    _, sent, asked = asyncio.run(exercise(tmp_path, monkeypatch, [action + "\n"]))
    assert not sent and len(asked) == 1


def test_uncertain_delivery_stops_without_another_message(tmp_path, monkeypatch):
    def no_ack(client):
        client.reply = {"ok": False, "error": "no acknowledgement"}

    result, sent, asked = asyncio.run(exercise(tmp_path, monkeypatch, ["press #3\npress #3\n"], after=no_ack))
    assert sent == ["press #3"] and not asked and result.status == "stopped"


def test_payment_still_has_its_own_mandatory_confirmation(tmp_path, monkeypatch):
    lines = ['type #1 "message"', "press return"]
    _, sent, asked = asyncio.run(
        exercise(tmp_path, monkeypatch, ["\n".join(lines) + "\npress #3\n"], button=dict(SEND, title="Send money"))
    )
    assert sent == lines and len(asked) == 1 and "Send money" in asked[0] and "again" not in asked[0]


@pytest.mark.parametrize("release", ["release all", "release mouse"])
@pytest.mark.parametrize("approve", [False, True])
def test_hold_requires_approval_before_the_mouse_goes_down(tmp_path, monkeypatch, release, approve):
    lines = ["press #3", "move 101 67", "hold mouse", release]
    _, sent, asked = asyncio.run(exercise(tmp_path, monkeypatch, ["\n".join(lines) + "\n"], approve=approve))
    assert sent == (lines if approve else lines[:2])
    assert len(asked) == 1 and "hold mouse" in asked[0]


@pytest.mark.parametrize("release", ["release all", "release mouse"])
def test_dragging_to_send_checks_the_drop_and_releases_at_the_origin(tmp_path, monkeypatch, release):
    lines = ["press #3", "move 21 22", "hold mouse", "move 101 67"]
    _, sent, asked = asyncio.run(exercise(tmp_path, monkeypatch, ["\n".join(lines + [release]) + "\n"]))
    assert sent == lines + ["move 21 22", release]
    assert len(asked) == 1 and release in asked[0]
