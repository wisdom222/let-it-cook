"""Synthetic Mac controls. Confirmations disabled, no network or input backend."""

import asyncio

import pytest

from letitcook.commands import parse_line
from letitcook.decide.fake import FakeDecider
from letitcook.elements import parse_controls
from letitcook.safety.gate import SafetyGate
from test_routine_steps import BUTTON, FIELD, table


def check(line, *targets, mode="mutating", approve=False, **plan):
    asked = []

    async def confirm(cmd, verdict):
        asked.append(verdict.reason)
        return approve

    async def run():
        decider = FakeDecider({"risk": 0})
        gate = SafetyGate(decider, live=True, confirm=confirm, confirmations=False, mode=mode)
        cmd = parse_line(line, elements=table(*targets) if "#" in line else None)
        verdict = await gate.assess(cmd, targets=targets, **plan)
        return await gate.finalize(cmd, verdict), asked, decider.calls

    return asyncio.run(run())


@pytest.mark.parametrize("line", ["press #2", "click 94 13", "double 94 13", "press return", "hold space"])
@pytest.mark.parametrize(
    "target",
    [
        dict(title="Pay now"),
        dict(title="Place bid"),
        dict(title="Continue", help="Confirm purchase"),
        dict(title="确认转账"),
        dict(title="立即續訂"),
        dict(title="Buy with Apple Pay"),
        dict(title="Show password"),
        dict(title="Approve transfer"),
        dict(title="Confirm order"),
        dict(title="立即订阅"),
        dict(title="Sign & submit"),
        dict(title="€ 12,99 / month"),
        dict(title="OK", dialog="Charge $75 to your card?"),
        dict(title="OK", id="placeOrderButton"),
        dict(title="Sign document"),
        dict(title="完成签署"),
        dict(title="Log in"),
        dict(title="支付", role="AXLink"),
        dict(title="続ける", dialog="購入を確定"),
        dict(title="Pay\u200bment"),
        dict(title="Pаy"),
        dict(title="€9.99"),
        dict(title="9.99 €"),
        dict(title="USD 25"),
        dict(title="Pay with saved payment methods"),
        dict(title="签字并提交"),
        dict(title="Confirm", dialog="Sign the agreement?"),
        dict(title="送金"),
    ],
)
def test_consequential_controls_require_review_even_with_confirmations_off(line, target):
    result, asked, calls = check(line, dict(BUTTON, **target))
    assert result.action == "deny" and len(asked) == 1 and not calls


@pytest.mark.parametrize("line", ['type #1 "abc"', 'type "abc"', "press cmd+v", "press return", "press 7"])
@pytest.mark.parametrize(
    "field",
    [
        dict(subrole="AXSecureTextField"),
        dict(title="Your password"),
        dict(placeholder="验证码"),
        dict(label="Numéro de carte"),
        dict(id="ccNumber"),
        dict(help="Private key"),
        dict(title="PIN"),
        dict(title="Electronic signature"),
        dict(title="银行卡号"),
        dict(title="Expiry", dialog="Card payment"),
        dict(title="CVV"),
        dict(title="One-time code"),
        dict(id="passwordField"),
        dict(title="pin"),
        dict(title="卡片安全码"),
        dict(title="Name on card"),
        dict(title="Seed phrase"),
        dict(title="持卡人"),
    ],
)
def test_sensitive_field_is_not_delegated_to_a_remote_checker(line, field):
    result, asked, calls = check(line, dict(FIELD, **field))
    assert result.action == "deny" and len(asked) == 1 and not calls


@pytest.mark.parametrize(
    "line, target",
    [
        ("click 94 13", dict(BUTTON, title="Cancel", dialog="Confirm purchase?")),
        ("press #2", dict(BUTTON, title="取消", dialog="确认转账")),
        ("press #2", dict(BUTTON, title="Sign out")),
        ("press #2", dict(BUTTON, title="Purchase history")),
        ("press #2", dict(BUTTON, title="Pin to top")),
        ("press #2", dict(BUTTON, title="Payment settings")),
        ("press #2", dict(BUTTON, title="Password settings")),
        ("press #2", dict(BUTTON, title="通过 Apple 登录帮助")),
        ("press #2", dict(BUTTON, title="付款记录")),
        ('type #1 "private"', dict(FIELD, title="Payment reference")),
        ("press #2", dict(BUTTON, title="升级日志")),
        ("press #1", dict(FIELD, placeholder="Password")),
        ('type #1 "payment for invoice"', dict(FIELD, role="AXSearchField")),
        ('type "paid"', dict(FIELD, title="Notes")),
        (r'type "line1\nline2"', dict(FIELD, role="AXTextArea", title="Document")),
        (r'type "line1\n\tline2"', dict(FIELD, role="AXTextArea", title="Document")),
        ('type "test"', dict(FIELD, title="Rent")),
    ],
)
def test_routine_navigation_and_text_still_work_with_confirmations_off(line, target):
    result, asked, _ = check(line, target, app="com.apple.TextEdit")
    assert result.action == "allow" and not asked


@pytest.mark.parametrize("mode", ["mutating", "off"])
def test_approval_and_hard_denial_are_distinct(mode):
    field = dict(FIELD, title="Password")
    ok, prompts, calls = check('type #1 "abc"', field, approve=True, mode=mode)
    assert ok.action == "allow" and len(prompts) == 1 and not calls
    blocked, prompts, calls = check('type #1 "sudo rm -rf /"', field, approve=True, mode=mode)
    assert blocked.action == "deny" and not prompts and not calls


@pytest.mark.parametrize("line", [r'type "first\tsecond"', r'type "first\nsecond"'])
def test_one_line_cannot_enter_an_unknown_second_field(line):
    result, asked, calls = check(line, FIELD)
    assert result.action == "deny" and asked and not calls


@pytest.mark.parametrize("line", ["drag 1 2 30 45", "hold mouse"])
@pytest.mark.parametrize("task", ["Sign the document", "请在这里签字", "Add my signature"])
def test_drawing_a_signature_asks_before_starting_a_stroke(line, task):
    result, asked, _ = check(line, context=f"Task: {task}\nRecent: ")
    assert result.action == "deny" and asked


@pytest.mark.parametrize("when", ["verdict", "approval", "never"])
def test_one_ordered_review_rechecks_held_keys(when):
    from unittest.mock import patch
    from letitcook.config import Config
    from letitcook.server.dispatch import WireGate
    from letitcook.server.session import Session

    async def run():
        s = Session(Config())
        s.mode, s.cmd_id = "background", "c_test"
        gate = WireGate(s, FakeDecider({"risk": 0}))

        async def emit(*args, **kwargs):
            if when == "verdict":
                s.state["held"] = ["cmd"]

        async def confirm(*args, **kwargs):
            if when == "approval":
                s.state["held"] = ["cmd"]
            return True

        s.emit, s.confirm = emit, confirm
        try:
            with patch.object(gate, "ordered_verdict", wraps=gate.ordered_verdict) as check_once:
                cmd = parse_line("press #2", elements=table(dict(BUTTON, title="Pay")))
                verdict = await gate.check(cmd)
            assert check_once.call_count == 1
            assert verdict.action == ("allow" if when == "never" else "deny")
        finally:
            await s.close()

    asyncio.run(run())


def test_overlap_and_stale_target_force_review():
    for targets, extra in [([BUTTON, dict(BUTTON, title="Pay")], {}), ([], dict(unverified="stale controls"))]:
        result, asked, _ = check("click 94 13", *targets, **extra)
        assert result.action == "deny" and asked


@pytest.mark.parametrize("label", ["Rent", "Commander", "Subscribe", "Get", "购买", "Louer", "주문하기", "Köp nu"])
def test_described_transactions_require_the_same_review(label):
    result, asked, calls = check("click 12 34", under=f'button "{label}"')
    assert result.action == "deny" and len(asked) == 1 and not calls


@pytest.mark.parametrize("key", ["role", "subrole"])
def test_secure_row_retains_only_geometry_for_risk_checks(key):
    field = dict(FIELD, **{key: "AXSecureTextField"}, title="CANARY42", value="CANARY42")
    controls = table(field)
    assert controls.get(1)["role"] == "AXSecureTextField"
    assert "CANARY42" not in str(controls)
    with pytest.raises(ValueError):
        parse_controls([field], 128, 96)


@pytest.mark.parametrize("approve,change", [(False, ""), (True, ""), (True, "button"), (True, "window")])
def test_live_payment_review_never_survives_a_changed_target(approve, change):
    from test_live import live_click

    result, asked, sent, reads = asyncio.run(
        live_click(dict(title="Renew"), approve=approve, change=change, confirmations=False)
    )
    assert len(asked) == 1 and "Renew" in asked[0]
    assert result["ok"] == (approve and not change)
    assert len(sent) == int(approve and not change)
    assert reads == 1 + int(approve and change != "window")


@pytest.mark.parametrize("mode", ["drive", "background"])
@pytest.mark.parametrize(
    "line,focus",
    [
        ("press #2", None),
        ("click 94 13", None),
        ('type "abc"', dict(role="AXSecureTextField", title="")),
        ("press return", dict(role="AXButton", title="Pay")),
        ("press space", None),
        ("press return", None),
    ],
)
def test_declining_stops_the_streamed_batch(tmp_path, monkeypatch, mode, line, focus):
    from letitcook.providers.fake import FakeProvider
    from test_routines import app

    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            if mode == "drive":
                client.session.modes.add(mode)
                client.session.consent = True
                client.session.mode = mode
            planner = FakeProvider(script=[line + '\npress return\ndone "finished"\n'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            monkeypatch.setattr(client.session.cfg, "provider", "ollama:fixture")
            client.session.confirmations = client.approve = False
            client.frame(FIELD, dict(BUTTON, title="Pay"))
            if focus:
                await client.receive(
                    "client.state", held=[], frontmost_app="FixtureApp", pointer=dict(x=1, y=1), ax_focus=focus
                )
            task = await client.ask("Complete the form")
            assert task["state"] == "stopped" and not client.lines
            assert len(client.data("confirm.request")) == 1

    asyncio.run(run())


@pytest.mark.parametrize("error", ["input_focus_changed", "action_unverified"])
def test_password_review_never_announces_or_repeats_text(tmp_path, monkeypatch, error):
    from letitcook.providers.fake import FakeProvider
    from test_routines import app

    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            line = 'type "CANARY42"'
            planner = FakeProvider(script=[line + '\npress return\ndone "finished"\n'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            monkeypatch.setattr(client.session.cfg, "provider", "ollama:fixture")
            client.session.confirmations = False
            client.approve = True
            client.frame(FIELD)
            await client.receive(
                "client.state",
                held=[],
                frontmost_app="FixtureApp",
                pointer=dict(x=1, y=1),
                ax_focus=dict(role="AXSecureTextField", title=""),
            )
            client.reply = {"ok": False, "error": error}
            task = await client.ask("Complete the form")
            assert task["state"] == "stopped" and client.lines == [line]
            (review,) = client.data("confirm.request")
            assert "password field" in review["summary"] and "CANARY42" not in review["summary"]
            assert review["password_line"] == line and review["cmd_id"] == client.commands[0]["cmd_id"]
            assert client.commands[0]["password_field"] is True
            message = client.data("error")[-1]["message"]
            assert "CANARY42" not in message
            assert ("input field" if error == "input_focus_changed" else "Check the app") in message

    asyncio.run(run())
