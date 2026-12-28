"""Mac quit and close shortcuts always ask, even at risk 0."""

import asyncio

import pytest

from test_gate_bypasses import FIELD, run
from test_hold_bypass_probes import gate, in_order, wire_check

from letitcook.commands import parse_line
from letitcook.config import Config
from letitcook.decide.fake import FakeDecider
from letitcook.safety.gate import SafetyGate
from letitcook.server.dispatch import WireGate
from letitcook.server.session import Session


@pytest.mark.parametrize("combo", ["cmd+q", "cmd+w", "command+q", "cmd+shift+q", "cmd+option+w", "cmd+shift+w"])
def test_quit_and_close_confirm_at_risk_zero_without_asking_the_decider(combo):
    decider = FakeDecider({"risk": 0})
    v = asyncio.run(SafetyGate(decider).check(parse_line(f"press {combo}")))
    assert v.action == "confirm" and v.reason.startswith("quits or closes:"), (combo, v)
    assert not decider.calls  # a rule, not a score
    # Losing unsaved work is not something the confirmations switch allows:
    # with confirmations off these still ask.
    off = SafetyGate(FakeDecider({"risk": 0}), confirmations=False)
    v = asyncio.run(off.check(parse_line(f"press {combo}")))
    assert v.action == "confirm" and v.reason.startswith("quits or closes:"), (combo, v)


def test_a_held_modifier_then_q_or_w_asks_too():
    g = gate()
    g.held = {"cmd"}
    for key in ("q", "w"):
        assert g.rule_check(parse_line(f"press {key}")).action == "confirm"
        assert g.rule_check(parse_line(f'type "{key}"')).action == "confirm"


@pytest.mark.parametrize("combo", ["cmd+t", "cmd+r", "cmd+l"])
def test_other_shortcuts_do_not_ask_by_rule(combo):
    assert SafetyGate().rule_check(parse_line(f"press {combo}")) is None


@pytest.mark.parametrize("combo", ["cmd+option+w", "cmd+w"])
def test_a_model_line_that_quits_asks_and_a_no_posts_nothing(monkeypatch, combo):
    """Over the real wire, in Background mode, at a low risk score: the
    client gets a confirmation, never the key press."""
    ran, asked = run(monkeypatch, [FIELD], f'press {combo}\ndone "closed"\n')
    assert len(asked) == 1 and not any(line.startswith("press") for line in ran), (ran, asked)


def test_a_held_key_the_client_names_its_own_way_counts():
    verdicts, asked = wire_check(["command"], ["press q"])
    assert verdicts[0].action == "deny" and verdicts[0].reason.startswith("quits or closes:")
    assert asked and asked[0][0] == "press q"


def test_reported_names_map_to_the_gate_names():
    s = Session(Config(decider="fake"))
    try:
        s.state["held"] = ["ctrl", "alt", "win", "rightalt", "Shift", "mouse_left", "fn"]
        assert WireGate(s, FakeDecider({"risk": 0})).reported_held() == {
            "control",
            "option",
            "cmd",
            "shift",
            "mouse",
            "fn",
        }
    finally:
        s.tasks.close()


@pytest.mark.parametrize(
    "lines",
    [
        ["hold cmd", 'type "q\\n"'],  # multiline text is named first
        ["hold cmd", "hold delete", "press q"],  # the delete combo is named first
        ["press cmd+delete+q"],
        ["press cmd+q+delete"],
        ["press cmd+forwarddelete+w"],
    ],
)
def test_a_close_named_after_another_rule_still_asks_with_confirmations_off(lines):
    """Another rule (multiline text, a delete combo) reads the line first;
    the close inside it must still ask with confirmations off. Nobody answers
    here, so asking ends in a refusal."""
    verdicts = asyncio.run(in_order(gate(confirmations=False), lines))
    *before, last = verdicts
    assert all(v.action == "allow" for v in before), [(v.action, v.reason) for v in before]
    assert last.action == "deny" and last.reason.startswith("quits or closes:"), (lines, last)
