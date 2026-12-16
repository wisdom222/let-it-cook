import asyncio

import httpx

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
    import pytest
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
