"""Ollama parse failures (#1060) and service outages share one retry before output."""

import asyncio

import httpx
import pytest

from letitcook.decide.fake import FakeDecider
from letitcook.providers.base import Delta, ProviderError, unreadable_reply
from letitcook.providers.fake import FakeProvider
from letitcook.types import Frame
from test_brain import _clicks, _live

# What providers/openai_compatible.py raises on Ollama's error event.
PARSE = "ollama error: XML syntax error on line 3: unexpected EOF"


class Planner(FakeProvider):
    """Plays one reply per call: a string is streamed, an exception is raised
    after the lines before it (a list: lines, then the error)."""

    def __init__(self, *replies):
        super().__init__()
        self.replies = list(replies)

    async def stream(self, messages, **kw):
        self.calls.append({"messages": messages, "images": kw["images"]})
        reply = self.replies.pop(0) if self.replies else 'done "nothing left"\n'
        parts = reply if isinstance(reply, list) else [reply]
        for part in parts:
            if isinstance(part, BaseException):
                raise part
            yield part


def run(*replies, max_turns=4):
    brain, _, backend, _ = _live(
        "", decider=FakeDecider({"risk": 0, "step_done": 0.99}), max_turns=max_turns, early_done_threshold=None
    )
    brain.provider = Planner(*replies)
    result = asyncio.run(brain.run("open the report"))
    return result, brain.provider, backend


def turn_of(call) -> str:
    """The "Turn N of M" the planner was told in that call."""
    text = call["messages"][1].content
    return text[text.rindex("Turn ") :].split(".")[0]


def test_the_parse_error_is_recognised_and_nothing_else_is():
    assert unreadable_reply(ProviderError(PARSE))
    assert unreadable_reply(ProviderError("ollama error: qwen tool call parsing failed"))
    assert not unreadable_reply(ProviderError("HTTP 500 from 127.0.0.1: model crashed"))
    assert not unreadable_reply(ProviderError("ollama error: model not found"))
    assert not unreadable_reply(RuntimeError(PARSE))  # not from a provider


def test_an_unreadable_reply_before_any_line_is_planned_once_more():
    result, provider, backend = run(ProviderError(PARSE), "click 100 200\n", max_turns=1)
    assert len(provider.calls) == 2
    assert _clicks(backend) == 1
    assert result.status != "error", result.error
    # The same turn again, with the reason; it does not use up a turn.
    assert turn_of(provider.calls[0]) == turn_of(provider.calls[1]) == "Turn 1 of 1"
    note = provider.calls[1]["messages"][1].content
    assert "could not be read by the model server" in note and "plain command lines" in note
    assert result.turns == 1


def test_a_second_unreadable_reply_for_the_same_turn_stops_with_a_clear_message():
    result, provider, backend = run(ProviderError(PARSE), ProviderError(PARSE), 'click 1 1\ndone "never"\n')
    assert len(provider.calls) == 2, "never a third call for one turn"
    assert _clicks(backend) == 0
    assert result.status == "error"
    assert "could not read the model's reply twice in a row" in result.error
    assert "XML syntax error" in result.error and "pick another model" in result.error


def test_never_again_once_a_line_of_the_turn_went_out():
    result, provider, backend = run(["click 100 200\n", ProviderError(PARSE)], 'click 100 200\ndone "twice"\n')
    assert len(provider.calls) == 1, "a line of the turn was handed on: planning again could repeat it"
    assert _clicks(backend) <= 1  # the stop may cancel it before it is posted; never twice
    assert result.status == "error" and "XML syntax error" in result.error
    assert "twice in a row" not in result.error


def test_another_provider_error_still_stops_at_once():
    result, provider, _ = run(ProviderError("HTTP 500 from 127.0.0.1: model crashed"), 'done "never"\n')
    assert len(provider.calls) == 1
    assert result.status == "error" and "HTTP 500" in result.error


def test_once_per_turn_a_later_turn_may_be_planned_again_too():
    result, provider, backend = run(
        ProviderError(PARSE),
        "click 100 200\n",  # turn 1, after one retry
        ProviderError(PARSE),
        "click 300 400\n",  # turn 2, after its own retry
        max_turns=2,
    )
    assert [turn_of(c) for c in provider.calls] == ["Turn 1 of 2", "Turn 1 of 2", "Turn 2 of 2", "Turn 2 of 2"]
    assert _clicks(backend) == 2
    assert result.status != "error", result.error
    assert result.turns == 2


def test_transient_failure_recovers_with_feedback_and_one_copy_of_inspected_pixels():
    from PIL import Image

    from letitcook.capture import encode_jpeg
    from letitcook.commands import parse_line

    brain, _, backend, _ = _live("", max_turns=1)
    brain.provider = Planner(httpx.ConnectError("test outage"), "click 100 200\n")
    brain.feedback.append("The app refused Save.")
    screen = brain.ring.newest()
    screen.jpeg = encode_jpeg(Image.new("RGB", (screen.width, screen.height)))
    brain._inspect(parse_line("inspect 10 20 10 5"), screen)
    result = asyncio.run(brain.run("open the report"))
    assert result.status != "error" and result.turns == 1 and _clicks(backend) == 1
    first, second = brain.provider.calls
    assert len(first["images"]) == 2 and first["images"] == second["images"]
    original, zoom = first["images"]
    assert original is screen and (zoom.width, zoom.height) == (40, 20)
    for call in (first, second):
        context = call["messages"][1].content
        assert context.count("The app refused Save.") == context.count("shows inspect (10, 20, 20, 25)") == 1


@pytest.mark.parametrize("output", ["click 10", "click 10 20\n", Delta("click", 9), " "])
def test_a_dropped_stream_after_any_output_never_replays_the_request(output):
    result, provider, backend = run([output, httpx.ReadError("dropped")], "click 10 20\n")
    assert result.status == "error" and len(provider.calls) == 1 and _clicks(backend) <= 1


@pytest.mark.parametrize("parse_first", [True, False])
def test_network_and_parse_errors_share_one_retry(parse_first):
    failures = [ProviderError(PARSE), httpx.RemoteProtocolError("dropped")]
    result, provider, backend = run(*(failures if parse_first else reversed(failures)), "click 10 20\n")
    assert result.status == "error" and len(provider.calls) == 2 and not backend.posted
    assert "twice in a row" not in result.error


@pytest.mark.parametrize(
    "reason", ["stop", "interrupted", "hold", "target", "deadline", "keys", "app", "clear", "speech", "cursor"]
)
def test_waiting_to_retry_can_never_resend_to_a_different_target_or_after_stop(reason):
    async def check():
        brain, _, backend, _ = _live("", max_seconds=0.05 if reason == "deadline" else 10)
        brain.provider = Planner(httpx.ReadTimeout("test timeout"), "click 10 20\n")
        brain.recall = lambda: ["Temporary context"]
        brain.notes_app = lambda: "Fixture"
        if reason == "keys":
            brain.gate.held.add("shift")
        if reason == "cursor":
            brain.cursor = lambda: (20, 50)
        call = asyncio.create_task(brain.run("open the report"))
        while not brain.provider.calls and not call.done():
            await asyncio.sleep(0)
        await asyncio.sleep(0.01)
        if reason == "stop":
            brain.killswitch.trigger("user stop")
        if reason == "interrupted":
            brain.interrupted.set()
        if reason == "hold":
            brain.ring.set_held(True)
            brain.ring.set_held(False)
        if reason == "target":
            brain.ring.push(Frame(b"other display", 1920, 1080, brain.clock.now()))
        if reason == "cursor":
            brain.cursor = lambda: (90, 70)
        if reason == "app":
            brain.notes_app = lambda: "Other app"
        if reason == "clear":
            brain.recall = lambda: []
        if reason == "speech":
            brain.task_from_partial = True
            brain.add_utterance("open the report from yesterday")
        result = await call
        assert len(brain.provider.calls) == 1 and _clicks(backend) == 0
        assert result.status == ("stopped" if reason in ("stop", "interrupted") else "error")

    asyncio.run(check())
