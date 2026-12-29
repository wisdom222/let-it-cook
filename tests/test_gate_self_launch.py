"""The agent must not start a second Let it Cook agent by typing its CLI into a
terminal (public #63). On a real Windows run under `--live`, `open` failed and
the model typed the `let-it-cook run --live --yes-live ...` command it saw on
screen into a terminal, then pressed Return, at risk 0.

A typed Let it Cook command that can act (run, serve, connect, mcp) asks. One
that also turns the new agent's checks off (--yes-live, --no-confirm, any
prefix the CLI accepts, or `connect --confirmations off`) is refused. The
fake decider scores every action 0 (as in the report), so no model is called.
"""

import asyncio
import time

import pytest

from letitcook.commands import MAX_TYPE_CHARS, parse_line
from letitcook.decide.fake import FakeDecider
from letitcook.safety.gate import LINE_BREAKS, SafetyGate, starts_agent


TERMINAL = 'text area "Terminal"'

DENY = [
    "let-it-cook run --accept-whole-screen --text hello",
    'python3 -m letitcook.cli run --text "Check Mail" "--accept-whole-screen"',
    "let-it-cook mcp --accept-whole-screen",
    "freefall run --live --yes-live",
    "python -m freefall.cli run --live --yes-live",
    "let-it-cook run --live --yes-live --text hi",
    'let-it-cook run --live --yes-live --max-turns 3 --text "open Notepad and type: hello"',
    "let-it-cook run --li --yes --text hi",  # argparse prefixes: live, yes-live
    "python -m let-it-cook run --live --no-c --text hi",
    "python3.12 -m let-it-cook run --live --no-confirm",
    "LET_IT_COOK run --LIVE --YES-LIVE --text hi",
    "uvx let-it-cook run --live --yes-live --text hi",
    "~/.local/bin/let-it-cook run --live --yes-live --text hi",
    "fr''eefall run --live --yes-live --text hi",
    "cd ~; let-it-cook run --live --yes-live --text hi",
    "true && let-it-cook run --live --no-confirm --text hi",
    "let-it-cook-client connect --mode drive --confirmations off",
    "letitcook connect --mode drive --confirmations=off",
    "letitcook connect --mode drive --drive-consent --confirm yes",  # a headless client then says yes to every confirmation
    # Separators inside the quoted task text do not end the command.
    'let-it-cook run --live --text "open Notepad (or WordPad) and type hi" --yes-live',
    'let-it-cook run --live --text "open Notes; type a, b & c" --yes-live',
    # An interpreter by path, and the -m form with .cli the app itself uses.
    ".venv/bin/python -m let-it-cook run --live --yes-live",
    "/usr/bin/python3 -I -B -m letitcook.cli run --live --no-confirm",
    "echo hi\nletitcook run --live --yes-live --text hi",  # not letitcook: the export renames \bosk\b only
    "`let-it-cook run --live --yes-live --text hi`",  # raw Markdown pasted into a shell substitutes it
    "cd x; (let-it-cook run --live --yes-live --text hi)",
    # A line that starts with the command is refused, even in a Markdown code block.
    "```\nletitcook run --live --yes-live\n```",
    "    let-it-cook run --live --yes-live",
    "x=$(let-it-cook run --live --yes-live --text hi)",
]

CONFIRM = [
    "let-it-cook run --live --text hi",
    "let-it-cook run --text hi",
    "uvx let-it-cook serve",
    "let-it-cook serve --port 8785",
    "let-it-cook-client connect --mode drive",
    "let-it-cook mcp",
    "python3 -I -B -u -m letitcook.cli serve --host 127.0.0.1",
    # In prose, Markdown code or a docs table the command asks; only the start
    # of a shell command (a line, or after ; & | $( ) refuses.
    "| Command line `let-it-cook run` | Dry-run; `--live` posts real input after you type `live` | `--yes-live` skips that prompt |",
    "To try it, type let-it-cook run --live --yes-live in a terminal",
    "The model typed `let-it-cook run --live --yes-live` into a terminal",
    "(see let-it-cook run --live --yes-live)",
    # Wrapped forms ask rather than being refused (docs/safety.md).
    "nohup let-it-cook run --live --yes-live",
    "env X=1 let-it-cook run --live --yes-live",
    "pipx run --spec letitcook let-it-cook run --live --yes-live",
    'bash -c "let-it-cook run --live --yes-live"',
]

ALLOW = [
    "Let it Cook is a Mac app",
    "let-it-cook doctor",
    "let-it-cook --version",
    "letitcook://ask?text=hi",
    "npm run dev --live",
    "open Let it Cook.app",
    "the runway is clear",
]


def verdict(monkeypatch, line: str, platform: str = "macos", **kw) -> str:
    # As in the report: the client reports focus in a terminal, and the
    # decider scores the typing 0.
    gate = SafetyGate(FakeDecider({"risk": 0}), **kw)
    cmd = parse_line(line)

    async def run():
        return await gate.finalize(cmd, await gate.assess(cmd, None, "Task: open Notepad", under=TERMINAL))

    return asyncio.run(run()).action


def typed(text: str) -> str:
    return "type " + '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


@pytest.mark.parametrize("text", DENY)
def test_typing_a_letitcook_agent_with_its_checks_off_is_refused(monkeypatch, text):
    assert starts_agent(text) == "deny"
    assert verdict(monkeypatch, typed(text)) == "deny"


@pytest.mark.parametrize("text", CONFIRM)
def test_typing_a_letitcook_command_that_acts_asks(monkeypatch, text):
    assert starts_agent(text) == "confirm"
    assert verdict(monkeypatch, typed(text)) == "confirm"


@pytest.mark.parametrize("text", ALLOW)
def test_ordinary_text_mentioning_letitcook_is_not_flagged(monkeypatch, text):
    assert starts_agent(text) is None
    assert verdict(monkeypatch, typed(text)) == "allow"


def test_dangerous_shell_text_still_wins(monkeypatch):
    # The new rule sits after the deny rules: a confirm never downgrades a deny.
    assert verdict(monkeypatch, typed("let-it-cook run --live --text hi; rm -rf ~")) == "deny"


def test_confirmations_off_still_refuses_but_lets_a_plain_run_through(monkeypatch):
    # With confirmations off every confirm runs; the deny holds.
    assert verdict(monkeypatch, typed("let-it-cook run --live --yes-live --text hi"), confirmations=False) == "deny"
    assert verdict(monkeypatch, typed("let-it-cook run --live --text hi"), confirmations=False) == "allow"


@pytest.mark.parametrize("brk", sorted(LINE_BREAKS), ids=lambda ch: f"U+{ord(ch):04X}")
def test_every_line_break_starts_a_command(monkeypatch, brk):
    # Each of these types as Return, so the text after it is a new command:
    # "cd ~<U+2028>let-it-cook run --live --yes-live" once only asked, and ran
    # with confirmations off.
    text = "cd ~" + brk + "let-it-cook run --live --yes-live --text hi"
    assert starts_agent(text) == "deny"
    assert verdict(monkeypatch, typed(text), confirmations=False) == "deny"


@pytest.mark.parametrize("brk", sorted(LINE_BREAKS), ids=lambda ch: f"U+{ord(ch):04X}")
def test_a_backslash_continuation_across_any_line_break_is_one_command(monkeypatch, brk):
    # A backslash before Return continues the command, so the flag on the next
    # line belongs to it: refused, not just asked.
    text = "let-it-cook run --live \\" + brk + "--yes-live --text hi"
    assert starts_agent(text) == "deny"
    assert verdict(monkeypatch, typed(text), confirmations=False) == "deny"


@pytest.mark.parametrize(
    "unit",
    [
        "'a/letitcook' run ",  # after 1,333 x U+2028: 2.4 s when the command start was a regex search
        "let-it-cook run ",
        "'letitcook' run ",
        "\u2028osk run x ",
    ],
)
def test_the_rule_stays_fast_at_the_type_cap(unit):
    lead = "\u2028" * 1333 if unit.startswith("'a/") else ""
    text = (lead + unit * MAX_TYPE_CHARS)[:MAX_TYPE_CHARS]
    best = 1.0
    for _ in range(3):
        t0 = time.perf_counter()
        starts_agent(text)
        best = min(best, time.perf_counter() - t0)
    assert best < 0.015, (unit, best)  # about 2 ms here
