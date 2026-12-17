import asyncio

import httpx
import pytest

from letitcook.providers import _http
from letitcook.providers.base import Message
from letitcook.providers.openai_compatible import OpenAICompatibleProvider


def collect(monkeypatch, body: str) -> list[str]:
    async def stream():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, text=body))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(_http, "client", lambda base_url: client)
            provider = OpenAICompatibleProvider("test", None, "https://example.invalid")
            return [s async for s in provider.stream([Message("user", "hello")])]

    return asyncio.run(stream())


def test_multiline_event_keeps_nested_data_and_ignores_comments(monkeypatch):
    body = (
        "event: message\r\n"
        'data: {"choices": [\r\n'
        ": keepalive\r\n"
        'data: {"delta": {"content": "hello"}}\r\n'
        "data:]}\r\n\r\n"
        "data: [DONE]\r\n\r\n"
        'data: {"choices": [{"delta": {"content": "ignored"}}]}\r\n\r\n'
    )
    assert collect(monkeypatch, body) == ["hello"]


def test_blank_line_discards_incomplete_event_and_eof_keeps_last_event(monkeypatch):
    body = 'data: {"choices":\n\ndata: {"choices":\ndata: [{"delta": {"content": "last"}}]}'
    assert collect(monkeypatch, body) == ["last"]


def test_terminator_flushes_only_the_last_multiline_event(monkeypatch):
    body = 'data: {"choices":\ndata: [{"delta":{"content":"last"}}]}\ndata: [DONE]\n'
    assert collect(monkeypatch, body + 'data: {"choices":[{"delta":{"content":"extra"}}]}') == ["last"]


def test_single_line_events_without_blank_separators(monkeypatch):
    body = (
        'data: {"choices": [{"delta": {"content": "one"}}]}\n'
        'data: {"choices": [{"delta": {"content": "two"}}]}\n'
        "data: [DONE]\n"
    )
    assert collect(monkeypatch, body) == ["one", "two"]


def test_bad_line_does_not_hide_next_complete_object(monkeypatch):
    body = 'data: not-json\ndata: {"choices": [{"delta": {"content": "ok"}}]}\n\n'
    assert collect(monkeypatch, body) == ["ok"]


def test_lost_event_cannot_turn_two_fragments_into_a_command(monkeypatch):
    from letitcook.providers.base import ProviderError

    body = (
        'data: {"choices": [{"delta":{"content":"click 4 "}}]}\n\n'
        "data: broken\n\n"
        'data: {"choices": [{"delta":{"content":"5"}}]}\n\n'
    )
    with pytest.raises(ProviderError, match="valid JSON"):
        collect(monkeypatch, body)


def test_held_open_stream_never_blocks_after_its_terminal_event(monkeypatch):
    class HeldOpen(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices": [{"delta":{"content":"first"}}]}\n\n'
            await allow_end.wait()
            yield b"data: [DONE]\n\n"
            await asyncio.Future()

    async def check():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=HeldOpen()))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(_http, "client", lambda base_url: client)
            provider = OpenAICompatibleProvider("test", None, "https://example.invalid")
            stream = provider.stream([])
            async with asyncio.timeout(1):
                assert await anext(stream) == "first"
                allow_end.set()
                assert await anext(stream, None) is None

    allow_end = asyncio.Event()
    asyncio.run(check())


def run_planner(monkeypatch, body, stop=False):
    from test_brain import make

    brain, _, backend, _ = make("", verify_done=False)
    brain.provider = OpenAICompatibleProvider("test", None, "https://example.invalid")
    requests = []

    def reply(request):
        requests.append(request)
        if stop:
            brain.killswitch.trigger("user stop")
        return httpx.Response(200, text=body)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            monkeypatch.setattr(_http, "client", lambda base_url: client)
            return await brain.run("Read the label")

    result = asyncio.run(run())
    assert len(requests) == 1 and b"data:image/" in requests[0].content
    assert not backend.posted
    return result


@pytest.mark.parametrize(
    "body,problem",
    [
        (": keepalive\n\n", "no stream events"),
        ("<html>login</html>", "no stream events"),
        ('{"choices":[{"message":{"content":"hello"}}]}', "no stream events"),
        ("data: [DONE]", "no text"),
        ('data: {"choices":[], "usage":{"prompt_tokens":7}}', "no text"),
        ('data: {"choices":[{"delta":{"role":"assistant"}}]}', "no text"),
        ('data: {"choices":[{"delta":{"content":"   "}}]}', "no text"),
        ('data: {"choices":[{"delta":{},"finish_reason":"length"}]}', "incomplete"),
    ],
)
def test_empty_planner_does_not_resend_the_screen(monkeypatch, body, problem):
    result = run_planner(monkeypatch, body)
    assert result.status == "error" and result.failed_model == "openai-compatible:test"
    assert problem in result.error and not result.commands


def test_stop_before_first_token_preserves_user_stop(monkeypatch):
    result = run_planner(monkeypatch, "data: [DONE]", stop=True)
    assert result.status == "stopped" and result.summary == "user stop" and not result.failed_model


def test_blank_tokens_can_precede_a_real_plan(monkeypatch):
    body = (
        'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":" \\n"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"done \\"ready\\""}}]}\n\n'
        'data: {"choices":[],"usage":{"prompt_tokens":7}}\n\ndata: [DONE]'
    )
    result = run_planner(monkeypatch, body)
    assert result.status == "done" and result.summary == "ready" and result.commands == 1
