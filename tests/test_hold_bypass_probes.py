"""A delete shortcut split across hold and press lines must still ask.

Ports public #332 (chenyangsu) as dev's gate takes it. The probes follow
the categories of Adel Dahani's (Platform) review of #332: reverse order,
modifier orders and right-hand keys, mixed chords, splits across other
actions, every sequence again with concurrent assess() and in-order
finalize() (the way the brain streams lines), both Mac delete keys,
and controls. No real model: a fake decider scores every action 0, so only
the combo rules can make a line ask; nobody confirms, so an ask is a deny.
"""

import asyncio

import pytest

from letitcook.commands import parse_line
from letitcook.config import Config
from letitcook.decide.fake import FakeDecider
from letitcook.safety.gate import SafetyGate
from letitcook.server.dispatch import WireGate
from letitcook.server.session import Session

FIELD = {"role": "AXTextField", "title": "Subject"}

MAC_SPLITS = [
    # public #332's own cases
    ["hold cmd", "press delete"],
    ["hold rightcmd", "press delete"],
    ["hold cmd", "hold shift", "press delete"],
    ["hold cmd", "hold option", "press delete"],
    ["hold cmd", "hold delete"],
    # reverse order: the key is down first, the modifier joins it
    ["hold delete", "press cmd"],
    ["hold delete", "hold cmd"],
    ["hold backspace", "hold command"],
    # modifier orders and right-hand keys
    ["hold shift", "hold cmd", "press delete"],
    ["hold option", "hold rightcmd", "press delete"],
    ["hold rightcmd", "hold rightshift", "press delete"],
    # mixed: part held, part pressed
    ["hold cmd", "press shift+delete"],
    ["hold cmd", "press option+delete"],
    # split across other actions
    ["hold cmd", "wait 100", "press delete"],
    ["hold cmd", "move 10 10", "hold mouse", "press delete"],
    ["hold cmd", "press t", "press delete"],
    ["hold cmd", "hold shift", "release shift", "press delete"],
    ["hold cmd", "move 10 10", "hold mouse", "release mouse", "press delete"],
    ["press cmd+forwarddelete"],
    ["hold rightcmd", "press shift+del"],
    ["hold forwarddelete", "hold cmd"],
    ["hold cmd", "hold del"],
]


def gate(**kw):
    return SafetyGate(FakeDecider({"risk": 0}), live=True, **kw)


async def in_order(g, lines):
    cmds = [parse_line(line) for line in lines]
    return [await g.finalize(c, await g.assess(c, targets=[FIELD])) for c in cmds]


async def streamed(g, lines):
    """Assess every line at once, before any has run, then finalize in
    order: what the brain does with a streamed turn."""
    cmds = [parse_line(line) for line in lines]
    assessed = await asyncio.gather(*(g.assess(c, targets=[FIELD]) for c in cmds))
    return [await g.finalize(c, v) for c, v in zip(cmds, assessed)]


def asks_last(verdicts):
    *before, last = verdicts
    assert all(v.action == "allow" for v in before), [(v.action, v.reason) for v in before]
    assert last.action == "deny" and last.reason.startswith("deletes:") and "not confirmed" in last.reason, (
        last.action,
        last.reason,
    )


@pytest.mark.parametrize("lines", MAC_SPLITS, ids=" / ".join)
@pytest.mark.parametrize("how", [in_order, streamed], ids=["in order", "streamed"])
def test_a_split_delete_shortcut_asks_on_macos(lines, how):
    asks_last(asyncio.run(how(gate(), lines)))


# ------------------------------------------------ risk check on held keys
def test_holding_a_key_that_is_not_a_modifier_gets_a_risk_check():
    async def go():
        decider = FakeDecider({"risk": 4})
        g = SafetyGate(decider, live=True)
        for line in ("hold cmd", "hold shift", "hold up", "release all"):
            assert (await g.check(parse_line(line))).action == "allow"
        assert decider.calls == []
        cmd = parse_line("hold delete")
        held = await g.finalize(cmd, await g.assess(cmd, targets=[FIELD]))
        return decider.calls, held

    calls, held = asyncio.run(go())
    assert calls and held.action == "deny" and "not confirmed" in held.reason


# ------------------------------------------------ the client's held keys (WireGate)
def wire_check(reported, lines, confirmations=True):
    """The app-client gate, its own held set empty (cleared on Paused or
    Listening, or a new connection) while the client reports `reported`."""

    async def go():
        s = Session(Config(decider="fake", confirmations=confirmations))
        try:
            s.mode = "background"
            s.cmd_id = "c_test"
            s.state["held"] = reported
            g = WireGate(s, FakeDecider({"risk": 0}))
            asked = []

            async def confirm(cmd, verdict):
                asked.append((cmd.raw, verdict.reason))
                return False

            g.confirm = confirm
            return [await g.check(parse_line(line)) for line in lines], asked
        finally:
            s.tasks.close()

    return asyncio.run(go())


@pytest.mark.parametrize("reported", [["cmd"], ["rightcmd"], ["shift", "cmd"]])
@pytest.mark.parametrize("line", ["press delete", "press del"])
def test_a_key_the_client_reports_held_counts_for_the_gate(reported, line):
    verdicts, asked = wire_check(reported, [line])
    assert verdicts[0].action == "deny" and verdicts[0].reason.startswith("deletes:")
    assert asked and asked[0][0] == line


def test_a_reported_mouse_button_makes_release_all_a_checked_release():
    s = Session(Config(decider="fake"))
    try:
        s.state["held"] = ["mouse_left"]
        g = WireGate(s, FakeDecider({"risk": 0}))
        assert g.mouse_held() and g.needs_risk_check(parse_line("release all"))
    finally:
        s.tasks.close()


@pytest.mark.parametrize("line", ["press delete", "hold forwarddelete", "press shift+del"])
def test_unknown_focus_cannot_authorize_a_delete(line):
    verdicts, asked = wire_check([], [line])
    assert verdicts[0].action == "deny" and "unknown" in asked[0][1]


@pytest.mark.parametrize("line", ["press delete", "hold forwarddelete", "press option+del"])
@pytest.mark.parametrize("role", ["AXRow", "AXList", "AXTable", "AXCell", "AXWebArea", "AXButton", "axtextfield"])
def test_any_non_field_target_requires_review_without_sending_a_screen(line, role):
    g = gate()
    row = dict(role=role, title="Inbox")
    v = asyncio.run(g.assess(parse_line(line), targets=[FIELD, row]))
    assert v.action == "confirm" and "Inbox" in v.reason and not g.decider.calls


@pytest.mark.parametrize("role", ["AXTextArea", "AXTextField", "AXSearchField", "AXComboBox"])
def test_text_editing_still_obeys_the_score_and_must_stay_in_a_field(role):
    c = parse_line("press delete")
    g = gate()
    v = asyncio.run(g.assess(c, targets=[{"role": role}]))
    assert v.action == "allow" and len(g.decider.calls) == 1 and c.edit_only


def test_an_unreadable_held_report_fails_closed():
    verdicts, asked = wire_check("cmd", ["press delete"])
    assert verdicts[0].action == "deny"


# ------------------------------------------------ controls
@pytest.mark.parametrize("release", ["release cmd", "release all"])
def test_letting_go_of_cmd_first_leaves_a_plain_delete(release):
    verdicts = asyncio.run(in_order(gate(), ["hold cmd", release, "press delete"]))
    assert [v.action for v in verdicts] == ["allow", "allow", "allow"]


@pytest.mark.parametrize("key", ["delete", "forwarddelete"])
def test_a_declined_hold_is_not_held(key):
    g = gate()
    first, declined = asyncio.run(in_order(g, [f"hold {key}", "hold cmd"]))
    assert first.action == "allow" and declined.action == "deny" and g.held == {key}


@pytest.mark.parametrize("key", ["delete", "forwarddelete"])
def test_confirmations_off_allows_and_names_the_shortcut(key):
    verdicts = asyncio.run(in_order(gate(confirmations=False), ["hold cmd", f"press {key}"]))
    assert verdicts[-1].action == "allow"
    assert verdicts[-1].reason == f"deletes: cmd+{key} (confirmations off)"


def test_forward_delete_does_not_erase_input_before_the_caret():
    g = gate()
    verdicts = asyncio.run(in_order(g, ['type "hello"', "press del"]))
    assert all(v.action == "allow" for v in verdicts) and g.typed_line == "hello"


@pytest.mark.parametrize("lines", [["hold cmd", "press t"], ["hold shift", "press delete"], ["hold cmd", "hold up"]])
def test_held_keys_that_make_no_delete_shortcut_do_not_ask(lines):
    assert [v.action for v in asyncio.run(in_order(gate(), lines))] == ["allow"] * len(lines)
