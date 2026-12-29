import asyncio

import httpx
import pytest

from letitcook.providers import _http
from letitcook.providers.base import Message, ProviderError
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
    body = (
        'data: {"choices": [{"delta":{"content":"click 4 "}}]}\n\n'
        "data: broken\n\n"
        'data: {"choices": [{"delta":{"content":"5"}}]}\n\n'
    )
    with pytest.raises(ProviderError, match="valid JSON"):
        collect(monkeypatch, body)


@pytest.mark.parametrize("terminal", ["", "message_stop", "response.completed"])
@pytest.mark.parametrize("close", ["eof", "timeout", "shutdown", "disconnect", "cancel"])
def test_only_the_http_tail_can_outlive_the_reply(monkeypatch, terminal, close):
    class DelayedBody(httpx.AsyncByteStream):
        closed = 0

        async def __aiter__(self):
            yield b'data: {"text":"first"}\n\n'
            if close != "cancel":
                end = '{"type":"' + terminal + '"}' if terminal else "[DONE]"
                yield f"data: {end}\n\n".encode()
            waiting.set()
            await release.wait()
            if close == "disconnect":
                raise httpx.ReadError("server closed")
            yield b'data: {"text":"trailing data"}\n\n'

        async def aclose(self):
            self.closed += 1
            closed.set()

    async def run():
        body = DelayedBody()
        transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=body))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(_http, "client", lambda _: client)
            stream = _http.sse_json("http://model.invalid", headers={}, payload={}, terminal=terminal)
            assert await anext(stream) == {"text": "first"}
            result = asyncio.create_task(anext(stream, None))
            try:
                await asyncio.wait_for(waiting.wait(), 1)
                if close == "cancel":
                    result.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await result
                    assert body.closed == 1
                else:
                    assert await result == ({"type": terminal} if terminal else None)
                    await stream.aclose()
                    assert not body.closed  # the user has the answer while the connection can still be reused
                    if close == "shutdown":
                        await _http.aclose_all()
                        assert body.closed == 1
                    if close in ("eof", "disconnect"):
                        release.set()
                await asyncio.wait_for(closed.wait(), 2)
                assert body.closed == 1
            finally:
                release.set()
                await _http.aclose_all()

    waiting, release, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    asyncio.run(run())


@pytest.mark.parametrize("newline", ["\r", "\n", "\r\n"])
@pytest.mark.parametrize("step", [1, 2, 5, 800])
def test_line_boundaries_are_independent_of_utf8_and_network_chunks(monkeypatch, newline, step):
    text = "中文\u2028line\u2029paragraph\x85end 👩🏽‍💻"
    body = newline.join(
        ['\ufeffdata: {"choices":[', 'data: {"delta":{"content":"' + text + '"}}]}', "", "data: [DONE]", ""]
    ).encode()

    class Split(httpx.AsyncByteStream):
        async def __aiter__(self):
            for start in range(0, len(body), step):
                yield body[start : start + step]

    async def run():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=Split()))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(_http, "client", lambda _: client)
            model = OpenAICompatibleProvider("test", None, "http://model.invalid")
            assert [s async for s in model.stream([])] == [text]

    asyncio.run(run())


@pytest.mark.parametrize(
    "parts, reason",
    [
        ([b'data: {"text": "bad\xff"}\n\n'], "UTF-8"),
        ([b'data: {"text": "', b"x" * 32], "too large"),
        ([b'data: {"text": "' + b"x" * 32 + b'"}\n\n'], "too large"),
        ([b'data: {"text":[\n'] + [b"data: 1234,\n"] * 10, "too large"),
    ],
)
def test_damaged_streams_close_before_following_commands(monkeypatch, parts, reason):
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            for part in parts:
                yield part
            pytest.fail("read past a broken event")

    async def run():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=Broken()))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(_http, "client", lambda _: client)
            monkeypatch.setattr(_http, "MAX_EVENT_BYTES", 32, raising=False)
            with pytest.raises(ProviderError, match=reason):
                await anext(_http.sse_json("http://model.invalid", headers={}, payload={}))

    asyncio.run(run())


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
