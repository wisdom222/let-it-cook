"""The pooled httpx client must not cross event loops.

`_http.client()` pools one AsyncClient per base URL for the whole process.
The CLI runs several `asyncio.run()` blocks (doctor --ping, bench --provider),
so a client created in one loop used to be handed to the next loop, where
httpx fails with "Event loop is closed" before sending anything.
"""

import asyncio
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, Mock

import pytest

from letitcook.providers._http import _origin, aclose_all, client, post_json, sse_json


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length", 0)))
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_interleaved_loops_keep_their_own_connection_to_the_same_service():
    async def get():
        return client("http://127.0.0.1:8179")

    with asyncio.Runner() as first, asyncio.Runner() as second:
        one, two = first.run(get()), second.run(get())
        try:
            assert one is not two and first.run(get()) is one
            second.run(aclose_all())
            assert two.is_closed and not one.is_closed
            assert first.run(get()) is one
        finally:
            first.run(aclose_all())
            second.run(aclose_all())
        assert one.is_closed


def test_only_loopback_clients_ignore_environment():
    async def check():
        try:
            for host in ("localhost", "127.0.0.2", "[::1]"):
                origin = _origin(f"http://{host}:8080/v1/chat?model=test")
                assert origin == f"http://{host}:8080"
                assert not client(origin).trust_env
                assert client(origin).timeout.read == 300
            assert client("https://localhost.example.com/v1").trust_env
            assert client("https://localhost.example.com/v1").timeout.read == 60
        finally:
            await aclose_all()

    asyncio.run(check())


def test_loopback_skips_proxy_but_remote_still_uses_it(monkeypatch):
    class Handler(_Handler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("content-length", 0)))
            # A proxy sees an absolute URL; the origin sees just the path.
            body = b'{"proxy":true}' if self.path.startswith("http://") else b'{"proxy":false}'
            if self.path.endswith("/stream"):
                body = b"data: " + body + b"\n\n"
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        local = f"http://127.0.0.1:{server.server_port}"
        for key in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("http_proxy", local)

        async def check():
            try:
                assert await post_json(local + "/chat", headers={}, payload={}) == {"proxy": False}
                remote = "http://model.invalid/chat"
                assert await post_json(remote, headers={}, payload={}) == {"proxy": True}
                events = sse_json(local + "/stream", headers={}, payload={}, base_url=local)
                assert [event async for event in events] == [{"proxy": False}]
            finally:
                await aclose_all()

        try:
            asyncio.run(check())
        finally:
            server.shutdown()


def test_pooled_client_is_not_reused_across_event_loops():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    server.block_on_close = False  # keep-alive handler threads outlive the test
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/v1/chat"
    try:

        async def call():
            # Let the old loop close its socket while keeping its client cached.
            return await post_json(url, headers={"Connection": "close"}, payload={"q": 1})

        assert asyncio.run(call()) == {"ok": True}
        # A second asyncio.run() is a new loop: reusing the first client fails.
        assert asyncio.run(call()) == {"ok": True}
    finally:
        server.shutdown()
        server.server_close()


def test_loopback_forms_that_skip_the_proxy():
    from letitcook.config import _is_loopback, ws_proxy

    # IPv4-mapped IPv6 and a fully qualified "localhost." are this Mac too.
    for host in (
        "localhost",
        "LOCALHOST.",
        "localhost.",
        "127.0.0.1",
        "127.9.9.9",
        "::1",
        "[::1]",
        "::ffff:127.0.0.1",
        "[::ffff:127.0.0.1]",
    ):
        assert _is_loopback(host), host
    for host in ("", None, "localhost.example.com", "10.0.0.1", "::ffff:10.0.0.1", "8.8.8.8", "example.com."):
        assert not _is_loopback(host), host
    assert ws_proxy("wss://[::ffff:127.0.0.1]:9/v1") is None
    assert ws_proxy("wss://localhost.:9/v1") is None
    assert ws_proxy("wss://api.example/v1") is True

    # httpx clients follow the same rule: no proxy for these hosts.
    async def check():
        try:
            assert not client("http://[::ffff:127.0.0.1]:8080").trust_env
            assert not client("http://localhost.:8080").trust_env
        finally:
            await aclose_all()

    asyncio.run(check())


def test_realtime_reuses_only_tls_configuration(monkeypatch):
    from letitcook.providers import _ws

    started, release = threading.Event(), threading.Event()
    loop_thread, factory = threading.get_ident(), ssl.create_default_context

    def load(**options):
        assert threading.get_ident() != loop_thread
        started.set()
        assert release.wait(2)
        return factory(**options)

    sockets = [AsyncMock() for _ in range(3)]
    dial = Mock(side_effect=sockets)
    monkeypatch.setattr(_ws.client, "connect", dial)
    monkeypatch.setattr(ssl, "create_default_context", Mock(side_effect=load))
    monkeypatch.setattr(_ws, "_context", None)
    monkeypatch.delenv("LET_IT_COOK_ALLOW_CLEARTEXT_BASE_URL", raising=False)

    async def run(url, **headers):
        async with _ws.connect(url, additional_headers=headers) as socket:
            return socket

    async def cold_start():
        stopped = asyncio.create_task(run("wss://stopped.invalid"))
        try:
            assert await asyncio.to_thread(started.wait, 1)
            active = asyncio.create_task(run("wss://a.invalid", Authorization="Bearer one"))
            await asyncio.sleep(0)
            stopped.cancel()
            with pytest.raises(asyncio.CancelledError):
                await stopped
        finally:
            release.set()
        return await active

    one = asyncio.run(cold_start())
    two = asyncio.run(run("wss://b.invalid", **{"x-goog-api-key": "two"}))
    assert one is not two
    asyncio.run(run("ws://127.0.0.1:9/v1"))
    with pytest.raises(ValueError, match="cleartext"):
        asyncio.run(run("ws://example.invalid/v1"))
    with pytest.raises(ValueError, match="credentials"):
        asyncio.run(run("wss://name@localhost:9/v1"))
    ssl.create_default_context.assert_called_once()
    a, b, c = (call.kwargs for call in dial.call_args_list)
    assert a["ssl"] is b["ssl"] and a["ssl"].check_hostname and a["ssl"].verify_mode == ssl.CERT_REQUIRED
    assert a["additional_headers"] == {"Authorization": "Bearer one"}
    assert b["additional_headers"] == {"x-goog-api-key": "two"}
    assert c["ssl"] is c["proxy"] is None
    for cm in sockets:
        cm.__aexit__.assert_awaited_once()


def test_finished_streams_reuse_the_socket_but_not_server_cookies():
    from letitcook.providers.anthropic import AnthropicProvider
    from letitcook.providers.openai_compatible import OpenAICompatibleProvider
    from letitcook.providers.openai_responses import OpenAIResponses

    requests = []
    bodies = {
        "/chat/completions": b'data: {"choices":[{"delta":{"content":"A"}}]}\n\ndata: [DONE]\n\n',
        "/responses": b'data: {"type":"response.output_text.delta","delta":"B"}\n\n'
        b'data: {"type":"response.completed","response":{}}\n\n',
        "/messages": b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"C"}}\n\n'
        b'data: {"type":"message_stop"}\n\n',
    }

    class Handler(_Handler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("content-length", 0)))
            requests.append((self.client_address, self.headers.get("cookie")))
            body = bodies[self.path]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Set-Cookie", "task=previous; Path=/")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    async def check(url):
        try:
            providers = [
                OpenAICompatibleProvider("demo", None, url),
                OpenAIResponses(api_key="fake", base_url=url),
                AnthropicProvider("demo", "fake", url),
            ]
            for _ in range(2):
                for p, expected in zip(providers, "ABC", strict=True):
                    assert [text async for text in p.stream([])] == [expected]
        finally:
            await aclose_all()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            asyncio.run(check(f"http://127.0.0.1:{server.server_port}"))
        finally:
            server.shutdown()
    assert requests == [(requests[0][0], None)] * 6
