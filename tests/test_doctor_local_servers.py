import asyncio

import httpx

from letitcook.cli import _local_servers
from letitcook.config import Config
from letitcook.providers import get_provider


def test_gateway_probes_overlap_and_only_use_their_own_key(monkeypatch):
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "other-server")
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    cfg = Config()
    for vendor in ("ollama", "vllm", "lmstudio"):
        assert "authorization" not in get_provider(f"{vendor}:test", cfg).headers()
    monkeypatch.setenv("OLLAMA_API_KEY", "gateway")
    assert get_provider("ollama:test", cfg).headers()["authorization"] == "Bearer gateway"
    assert get_provider("openai-compatible:test", cfg).headers()["authorization"] == "Bearer other-server"
    started = []
    sent = {}

    async def handle(request):
        sent[request.url.port] = request.headers.get("authorization")
        await asyncio.sleep(0)
        started.append(len(sent))
        return httpx.Response(200, json={"data": []})

    rows = asyncio.run(_local_servers(cfg, transport=httpx.MockTransport(handle)))
    assert started == [3, 3, 3]
    assert sent == {11434: "Bearer gateway", 1234: None, 8000: None}
    assert [vendor for vendor, _ in rows] == ["ollama", "lmstudio", "vllm"]


def test_local_servers_requires_200_openai_json_and_skips_loopback_proxy(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")

    def handler(request: httpx.Request) -> httpx.Response:
        port = request.url.port
        if port == 11434:
            return httpx.Response(200, json={"object": "list", "data": [{"id": "llama3"}]})
        if port == 1234:
            return httpx.Response(403, text="proxy denied")
        if port == 8000:
            return httpx.Response(200, text="<html>not an openai server</html>")
        raise AssertionError(f"unexpected port {port}")

    cfg = Config()
    status = dict(asyncio.run(_local_servers(cfg, transport=httpx.MockTransport(handler))))
    assert status["ollama"] == f"reachable at {cfg.base_url('ollama')} (1 models)"
    assert status["lmstudio"] == f"HTTP 403 ({cfg.base_url('lmstudio')})"
    assert status["vllm"] == f"unexpected response ({cfg.base_url('vllm')})"


def test_local_servers_loopback_does_not_hit_proxy(monkeypatch):
    seen_trust_env = []
    real_client = httpx.AsyncClient

    class SpyClient(real_client):
        def __init__(self, *args, **kwargs):
            seen_trust_env.append(kwargs.get("trust_env", True))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", SpyClient)
    status = dict(
        asyncio.run(
            _local_servers(
                Config(), transport=httpx.MockTransport(lambda request: httpx.Response(503, text="Service Unavailable"))
            )
        )
    )
    assert seen_trust_env == [False, True]
    assert all(not msg.startswith("reachable") for msg in status.values())
