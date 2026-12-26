import asyncio
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, TextIOWrapper

import pytest

from letitcook.cli import main
from letitcook.providers.fake import FakeProvider
from letitcook.telemetry import read_run
from test_routines import app


def test_input_and_provider_echo_are_private_even_when_truncated(tmp_path):
    from letitcook.telemetry import Telemetry
    from test_brain import make

    text = "CANARY42" * 60
    brain, planner, backend, _ = make([], verify_done=False)
    output = []
    brain.print = output.append
    brain.telemetry = Telemetry(tmp_path, brain.clock)

    async def stream(*args, **kwargs):
        if backend.posted:
            raise RuntimeError("Rejected " + text)
        yield f'write "{text}"\n'

    planner.stream = stream
    try:
        result = asyncio.run(brain.run("Fill the draft"))
    finally:
        brain.telemetry.close()
    assert result.status == "error" and "RuntimeError" in result.error
    assert "CANARY42" not in str(output) + result.error + brain.telemetry.path.read_text()


def test_cli_keeps_input_out_of_replay_and_notes_without_leaking_across_jobs(tmp_path, monkeypatch, capsys):
    from test_cli_task_history import run_request

    text = "CANARY42"
    script = f'write "{text}"\nnote "Added {text}"\ndone "Added {text}"\n'
    prompts = run_request(monkeypatch, tmp_path, f"输入 {text}", script)
    assert text in prompts[0]
    path = next((tmp_path / "runs").glob("*.jsonl"))
    assert main(["replay", str(path)]) == 0
    assert text not in path.read_text() + capsys.readouterr().out
    assert text.encode() not in (tmp_path / "tasks.sqlite").read_bytes()
    run_request(monkeypatch, tmp_path, "Find a label", f'done "Found {text}"\n')
    assert f"Found {text}" in capsys.readouterr().out


@pytest.mark.parametrize("line", ['type "CANARY42"', 'write: "CANARY42"', "Type #4 “CANARY42”"])
def test_standalone_clock_cannot_print_input(line):
    from letitcook.brain import timing_table
    from letitcook.clock import ActionTiming

    timing = ActionTiming(1, 2, line, extra={"error": "CANARY42"})
    assert "CANARY42" not in timing_table([timing]) + str(timing.to_dict())


def test_replay_omits_input_in_older_model_lines_without_rewriting_the_file(tmp_path, capsys):
    path = tmp_path / "old.jsonl"
    old = json.dumps({"type": "turn_done", "text": '1. write "CANARY42"\npress return\ntype #3 "CANARY42"'})
    path.write_text(old + "\n")
    assert main(["replay", str(path)]) == 0
    output = capsys.readouterr().out
    assert "CANARY42" not in output and "press return" in output
    assert path.read_text() == old + "\n"


def test_escaping_during_ack_never_records_prompt_or_partial_input(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            client.reply = None
            plan = FakeProvider(script=['type "CANARY42"\ndone "Added CANARY42"\n'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: plan)
            await client.receive("input.text.append", text="Fill the draft")
            await asyncio.wait_for(client.blocked.wait(), 2)
            await client.receive("computer.input.nack", scope="escape", cmd_ids=[], released=[])
            assert client.lines == ['type "CANARY42"']
            assert client.session.job.cancelled() and not client.session.pending
            assert "CANARY42" not in str(client.data("task.updated")) + client.session.telemetry.path.read_text()

    asyncio.run(run())


@pytest.mark.parametrize("guide", [False, True])
def test_input_stays_in_execution_and_out_of_diagnostics(tmp_path, monkeypatch, guide):
    from letitcook.brain import loop, timing_table
    from letitcook.commands import quote
    from letitcook.telemetry import Telemetry
    from test_brain import make

    text = 'CANARY42 我🪶 "quoted" ' * 4 + "\nline2"
    line = "type " + quote(text)
    brain, provider, backend, _ = make(
        [line + "\n", f"note {quote(text)}\ndone {quote(text)}\n"], verify_done=False, guide=guide
    )
    brain.transcript.append("PRIVATE_TRANSCRIPT")
    brain.telemetry = Telemetry(tmp_path, brain.clock)
    output, builds = [], []
    brain.print = output.append
    original = loop.build_context
    monkeypatch.setattr(loop, "build_context", lambda **kw: builds.append(1) or original(**kw))
    try:
        result = asyncio.run(brain.run("Fill the draft"))
    finally:
        brain.telemetry.close()
    sent = "".join(e.text for e in backend.posted if e.kind == "unicode")
    assert sent == ("" if guide else text)
    if not guide:
        assert result.timings[0].command == line
        assert "CANARY42" in provider.calls[1]["messages"][1].content
    path = brain.telemetry.path
    log = path.read_text()
    assert "Fill the draft" in log and "PRIVATE_TRANSCRIPT" not in log
    assert "CANARY42" not in log + str(output) + timing_table(result.timings)
    assert len(builds) == len(provider.calls)


@pytest.mark.parametrize("target", ["", "#1 "])
def test_planned_text_does_not_enter_app_notes_or_timing_history(tmp_path, monkeypatch, target):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            line = f'type {target}"CANARY42"'
            plan = FakeProvider(script=[line + '\nnote "Typed CANARY42"\ndone "Added CANARY42"\n'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: plan)
            task = await client.ask("Fill the draft")
            assert line in client.lines and task["state"] == "done"
            s = client.session
            assert "CANARY42" not in str((task, s.history, s.acted, s.action_times)) + s.telemetry.path.read_text()

    asyncio.run(run())


def test_replay_instant_commands_without_their_arguments(tmp_path, monkeypatch, capsys):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            task = await client.ask("type private words")
            assert "private words" not in str((task["notes"], client.session.acted, client.session.action_times))
            client.reply = {"ok": False, "error": "private failure"}
            await client.ask("scroll down")
            return client.session.telemetry.path, client.data("clock.report")

    path, reports = asyncio.run(run())
    events = read_run(path)
    timings = [e for e in events if e["type"] == "timing"]
    assert [e["command"] for e in timings] == ["type", "scroll"]
    assert [e["clocks"]["dispatch"] for e in timings] == [r["disp"] for r in reports]
    assert all(e["clocks"][k] is None for e in timings for k in ("transport", "inference", "line"))
    assert "private" not in path.read_text(encoding="utf-8")
    assert main(["replay", str(path)]) == 0
    output = capsys.readouterr().out
    assert "done: type" in output and "stopped: scroll" in output and "disp" in output


def test_replay_selects_latest_app_session_by_modification_time(tmp_path, capsys):
    old = tmp_path / "z-older.jsonl"
    new = tmp_path / "a-newer.jsonl"
    for path, summary, mtime_ns in (
        (old, "old run", 1_700_000_000_000_000_000),
        (new, "new run", 1_700_000_001_000_000_000),
    ):
        path.write_text(
            json.dumps({"type": "run_done", "t": 1.0, "status": "done", "summary": summary}) + "\n", encoding="utf-8"
        )
        os.utime(path, ns=(mtime_ns, mtime_ns))
    assert main(["replay", str(tmp_path)]) == 0
    assert "new run" in capsys.readouterr().out


def test_replay_ignores_directories_with_jsonl_suffix(tmp_path, capsys):
    (tmp_path / "archive.jsonl").mkdir()
    assert main(["replay", str(tmp_path)]) == 1
    assert "no runs" in capsys.readouterr().out


@pytest.mark.parametrize(
    "encoding, expected",
    [
        ("cp1252", "café " + r"\u4f60\u597d \U0001f600"),
        ("utf-8", "café 你好 😀"),
    ],
)
def test_replay_redirected_output(tmp_path, encoding, expected):
    path = tmp_path / "run.jsonl"
    text = "café 你好 😀"
    events = [
        {"type": "turn_done", "text": f'say "{text}"'},
        {"type": "timing", "turn": 1, "index": 1, "command": f'say "{text}"'},
        {"type": "run_done", "t": 1, "status": "done", "summary": text},
    ]
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    buf = BytesIO()
    with TextIOWrapper(buf, encoding=encoding, write_through=True) as out, redirect_stdout(out):
        assert main(["replay", str(path)]) == 0
        assert out.encoding == encoding and out.errors == "strict"
        output = buf.getvalue().decode(encoding)
    assert output.count(f'say "{expected}"') == 2
    assert f"done: {expected}" in output


def test_replay_error_with_unencodable_path(tmp_path):
    path = tmp_path / "你好.jsonl"
    path.write_bytes(b"invalid\n")
    buf = BytesIO()
    with TextIOWrapper(buf, encoding="cp1252", write_through=True) as err, redirect_stderr(err):
        assert main(["replay", str(path)]) == 1
        message = buf.getvalue().decode("cp1252")
    assert r"\u4f60\u597d.jsonl" in message and "line 1" in message
