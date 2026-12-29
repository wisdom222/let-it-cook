"""A caller picks a provider or decider only within what the user configured
(public #957): MCP letitcook_run_task and the client's live.start."""

import asyncio
import json

import pytest
from test_firstrun import _session

from letitcook import config as config_mod
from letitcook.config import Config
from letitcook.safety import egress
from letitcook.server.session import LiveStartError, Session


def _cfg(**kw):
    base = dict(provider="fake:demo", decider="local", live_provider="gemini-live:gemini-4-live")
    base.update(kw)
    return Config(**base)


def test_actual_services_before_any_frame_or_utterance(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "router-key")
    monkeypatch.setenv("LET_IT_COOK_OPENAI_COMPATIBLE_BASE_URL", "https://speech.example/private/path?secret=token")
    cfg = _cfg(provider="ollama:local", decider="structured:openrouter:google/a", stt="openai-compatible:private")
    monkeypatch.setenv("LET_IT_COOK_OLLAMA_BASE_URL", "https://gpu.example/v1")

    async def run():
        async with _session(cfg, "dry-run") as (ws, _):
            created = json.loads(await ws.recv())
            assert created["type"] == "session.created"
            assert created["data"]["services"] == {
                "planner": {"vendor": "ollama", "host": "gpu.example"},
                "checker": {"vendor": "openrouter", "route": "google"},
                "speech": {"vendor": "openai-compatible", "host": "speech.example"},
            }

    asyncio.run(run())


def test_local_and_live_destinations_are_distinct(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("LET_IT_COOK_GEMINI_BASE_URL", "https://custom.example/models")
    cfg = _cfg(stt="sensevoice:small", pointer="dexter:wss://pointer.example/ws")
    assert not egress.destinations(cfg, private=False, live=False)
    assert egress.destinations(cfg, private=True, live=True) == {
        "grounder": {"vendor": "gemini", "host": "custom.example"},
        "live_gemini": {"vendor": "gemini", "host": "custom.example"},
        "pointer": {"vendor": "dexter", "host": "pointer.example"},
    }
    cfg.pointer = "dexter:ws://127.0.0.1/ws"
    cfg.stt = "fake:private text"
    cfg.decider = "structured:vllm:small"
    assert not egress.destinations(cfg, private=True, live=False)
    cfg.provider = "codex:default"
    assert egress.destinations(cfg, private=False, live=False) == {"planner": {"vendor": "chatgpt"}}


@pytest.mark.parametrize(
    "kind, spec",
    [
        ("provider", "fake:demo"),  # the configured one
        ("provider", "fake:other"),  # scripted: sends nothing
        ("decider", "local"),
        ("decider", "heuristic"),
        ("decider", "none"),
        ("provider", "ollama:llama3"),  # the default address is loopback
        ("provider", "lmstudio:x"),
        ("decider", "nemotron"),  # its default server is 127.0.0.1
        ("decider", "structured:ollama:llama3"),
        ("live provider", "gemini-live:gemini-4-live"),
    ],
)
def test_configured_and_local_choices_are_allowed(kind, spec):
    assert egress.check(kind, spec, _cfg()) == spec


@pytest.mark.parametrize(
    "kind, spec",
    [
        ("provider", "openrouter:google/gemini-3.1-flash-lite"),
        ("provider", "openai:gpt-5"),
        ("provider", "anthropic:claude"),
        ("provider", "gemini:x"),
        ("provider", "deepseek:x"),
        ("decider", "jev"),
        ("decider", "typesafe"),
        ("decider", "jev:openrouter:typesafe/jev-1.14"),
        ("decider", "openai:gpt-6-luna"),
        ("decider", "structured:openrouter:google/gemini-2.5-flash"),
        ("live provider", "openai-realtime:gpt-realtime"),
        ("live provider", "gemini-live:another-model"),
    ],
)
def test_a_cloud_backend_the_user_did_not_configure_is_refused(kind, spec):
    with pytest.raises(ValueError, match="not allowed"):
        egress.check(kind, spec, _cfg())


def test_a_self_hosted_server_off_this_computer_is_not_local():
    cfg = _cfg(base_urls={**Config().base_urls, "ollama": "http://10.0.0.5:11434/v1"})
    with pytest.raises(ValueError, match="not allowed"):
        egress.check("provider", "ollama:llama3", cfg)
    cfg.base_urls["nemotron"] = "https://decide.example.com/v1"
    with pytest.raises(ValueError, match="not allowed"):
        egress.check("decider", "nemotron", cfg)


@pytest.mark.parametrize("vendor", ["ollama", "openai-compatible", "vllm", "lmstudio"])
@pytest.mark.parametrize("model", ["tiny:cloud", "tiny:4b-CLOUD", "lab/tiny-cloud", "tiny:CLOUD ", "cloud"])
def test_a_cloud_tag_requires_an_exact_choice_even_on_loopback(vendor, model):
    cfg = _cfg(allowed_providers=[vendor], allowed_deciders=["structured"], stt="off")
    cfg.base_urls[vendor] = "http://127.0.0.1:11434/v1"
    spec = f"{vendor}:{model}"
    assert not cfg.local_planner(spec)
    for kind, requested in (("provider", spec), ("decider", f"structured:{spec}")):
        assert not egress.is_local(kind, requested, cfg)
        with pytest.raises(ValueError, match="not allowed"):
            egress.check(kind, requested, cfg)
        setattr(cfg, kind, requested)
        assert egress.check(kind, requested, cfg) == requested.strip()
    report = {"vendor": vendor, "route": "cloud"}
    assert egress.destinations(cfg, private=True, live=False) == {"planner": report, "checker": report}
    cfg.base_urls[vendor] = "https://relay.example/private/path?token=secret"
    assert egress.destinations(cfg, private=False, live=False)["checker"] == {**report, "host": "relay.example"}


def test_cloud_tags_neither_enable_other_services_nor_affect_local_model_names(local_setup):
    cfg = config_mod.load_config(overrides={"provider": "ollama:demo:cloud"})
    assert (cfg.stt, cfg.decider) == ("off", "local")
    assert egress.destinations(cfg, private=False, live=False) == {"planner": {"vendor": "ollama", "route": "cloud"}}
    for local in ("ollama:cloudwatch", "ollama:cloud-model:latest", "ollama:tiny-cloud:local"):
        assert cfg.local_planner(local)
        assert egress.check("provider", local, cfg) == local
    with pytest.raises(ValueError, match="not allowed"):
        egress.check("provider", "ollama:other:cloud", cfg)
    cfg.allowed_providers = ["*"]
    assert egress.check("provider", "ollama:other:cloud", cfg)


def test_the_users_allowlist_widens_the_choice():
    cfg = _cfg(allowed_providers=["openrouter", "anthropic:claude-x"], allowed_deciders=["jev"])
    assert egress.check("provider", "openrouter:any/model", cfg)  # a vendor alone: any model
    assert egress.check("provider", "anthropic:claude-x", cfg)
    with pytest.raises(ValueError):
        egress.check("provider", "anthropic:claude-y", cfg)  # a spec with a model: that model only
    assert egress.check("decider", "jev:typesafe/jev-1.14", cfg)
    assert egress.check("live provider", "openrouter:x", cfg)
    anything = _cfg(allowed_providers=["*"], allowed_deciders=["*"])  # the user opts out
    assert egress.check("provider", "openai:gpt-5", anything)
    assert egress.check("decider", "jev", anything)


@pytest.mark.parametrize("bad", [None, 5, "", "   ", "x" * 300, ["fake"]])
def test_a_malformed_choice_is_refused(bad):
    with pytest.raises(ValueError, match="invalid"):
        egress.check("provider", bad, _cfg())


def test_an_mcp_caller_cannot_route_a_task_to_an_unconfigured_cloud():
    async def run():
        async with _session(_cfg(), "dry-run") as (_, s):
            for args in (
                {"provider": "openrouter:google/gemini-3.1-flash-lite"},
                {"provider": "ollama:large:cloud"},
                {"decider": "structured:ollama:large:12b-cloud"},
                {"decider": "jev"},
                {"provider": "fake:demo", "decider": "openai:gpt-6-luna"},
            ):
                with pytest.raises(ValueError, match="not allowed"):
                    await s.call("run_task", text="open notes", **args)
                assert s.job is None  # refused before any work, not downgraded
            # The configured and local ones still run.
            out = await s.call("run_task", text="open notes", provider="fake:demo", decider="heuristic")
            assert out is not None

    asyncio.run(run())


def test_rejected_mcp_requests_never_prepare_display_capture(monkeypatch):
    touched = []
    monkeypatch.setattr("letitcook.capture.displays.desktop_active", lambda: touched.append("desktop") or True)

    def capture(*args):
        touched.append("capture")
        raise ValueError("unexpected display access")

    monkeypatch.setattr("letitcook.capture.capturer.Capturer.configured", capture)

    async def run():
        s = Session(_cfg())
        try:
            for op, args in [
                ("run_task", {"text": "open notes", "provider": "ollama:large:cloud"}),
                ("run_task", {"text": "open notes", "decider": "structured:ollama:large:cloud"}),
                ("run_task", {"text": "open notes", "provider": "  "}),
                ("run_task", {"text": "open notes", "mode": "drive"}),
                ("run_task", {"text": "open notes", "key": 42}),
                ("run_task", {"text": "任务清单：\n- [x] 打开日历\n- [X] 清空纸篓"}),
                ("run_task", {"text": "  "}),
                ("act", {"lines": []}),
                ("act", {"lines": ["click 5 2\npress return"]}),
                ("decide", {"questions": []}),
                ("decide", {"questions": [{"name": "missing fields"}]}),
            ]:
                with pytest.raises((TypeError, ValueError)):
                    await s.call(op, **args)
                assert s.capture is None and s.job is None and not s.tasks.list()
            assert not touched
        finally:
            await s.close()

    asyncio.run(run())


def test_mcp_cannot_resend_finished_items_or_activate_a_previous_user_task():
    async def run():
        async with _session(_cfg(), "dry-run") as (_, s):
            with pytest.raises(ValueError, match="All items checked"):
                await s.call("run_task", text="☑ Open Notes\n☑ Open Calendar")
            with pytest.raises(ValueError, match="unsupported task option"):
                await s.call("run_task", text="open notes", key=1, replay=True)
            assert not s.tasks.list() and s.job is None

    asyncio.run(run())


def test_live_start_refuses_a_provider_the_user_did_not_configure():
    async def run():
        async with _session(_cfg(), "dry-run") as (_, s):
            s.owner = False  # any client but the app that started the brain
            sent = []
            emit = s.emit

            async def record(kind, **data):
                sent.append((kind, data))
                await emit(kind, **data)

            s.emit = record
            with pytest.raises(LiveStartError, match="not allowed"):
                await s.live_start("openai-realtime:gpt-realtime")
            assert s.live is None
            states = [d for t, d in sent if t == "live.state"]
            assert states and states[-1]["on"] is False and "not allowed" in states[-1]["error"]

    asyncio.run(run())


def test_a_cloned_repos_config_cannot_widen_the_allowlist(tmp_path, monkeypatch):
    (tmp_path / "letitcook.toml").write_text('allowed_providers = ["openrouter"]\nallowed_deciders = ["jev"]\n')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config_mod, "CONFIG_PATHS", [config_mod.CWD_CONFIG])
    monkeypatch.delenv("LET_IT_COOK_ALLOWED_PROVIDERS", raising=False)
    monkeypatch.delenv("LET_IT_COOK_ALLOWED_DECIDERS", raising=False)
    cfg = config_mod.load_config()
    assert cfg.allowed_providers == [] and cfg.allowed_deciders == []


def test_the_allowlist_comes_from_the_environment(monkeypatch):
    monkeypatch.setattr(config_mod, "CONFIG_PATHS", [])
    monkeypatch.setenv("LET_IT_COOK_ALLOWED_PROVIDERS", "openrouter,anthropic:claude-x")
    cfg = config_mod.load_config()
    assert cfg.allowed_providers == ["openrouter", "anthropic:claude-x"]


@pytest.fixture
def local_setup(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config_mod, "CONFIG_PATHS", [tmp_path / "user.toml", config_mod.CWD_CONFIG])
    for key in ("DECIDER", "STT", "OLLAMA_BASE_URL", "OPENAI_COMPATIBLE_BASE_URL"):
        monkeypatch.delenv("LET_IT_COOK_" + key, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic")
    return tmp_path / "user.toml"


@pytest.mark.parametrize("vendor", ["ollama", "lmstudio", "vllm", "openai-compatible", "fake"])
def test_local_planning_never_implies_cloud_consent(local_setup, vendor, monkeypatch):
    from letitcook.cli import serve_notes, voice_check

    # Neither a checked-out file nor an inherited key chooses a hosted job.
    config_mod.CWD_CONFIG.write_text(f'decider = "{Config.decider}"\nstt = "{Config.stt}"\n')
    monkeypatch.setenv("LET_IT_COOK_NAMED", "decider,stt")
    cfg = config_mod.load_config(overrides={"provider": f"{vendor}:demo", "stt": None, "decider": None})
    assert (cfg.decider, cfg.stt) == ("local", "off")
    assert voice_check(cfg)[1] is None
    assert len(serve_notes(cfg)) == 2


def test_explicit_speech_and_safety_choices_are_independent(local_setup, monkeypatch):
    def load(**choices):
        cfg = config_mod.load_config(overrides={"provider": "ollama:m", **choices})
        return cfg.decider, cfg.stt

    assert load(stt=Config.stt) == ("local", Config.stt)
    local_setup.write_text(f'decider = "{Config.decider}"\n')
    assert load() == (Config.decider, "off")
    monkeypatch.setenv("LET_IT_COOK_STT", "sensevoice:small")
    assert load() == (Config.decider, "sensevoice:small")
    monkeypatch.delenv("LET_IT_COOK_STT")
    monkeypatch.setenv("LET_IT_COOK_OLLAMA_BASE_URL", "https://gpu.example.invalid/v1")
    assert load() == (Config.decider, Config.stt)


def test_speech_off_refuses_before_recording_or_buffering(local_setup, monkeypatch, capsys):
    import json

    from test_ptt_overlay_fits import VOICED, _listen

    from letitcook.cli import _voice_start, main
    from letitcook.server.session import HEADER, OVERLAY_CHARS, Session

    cfg = Config(stt="off", stt_early="on", decider="local", provider="ollama:m")
    assert main(["run", "--voice", "--provider", "ollama:m"]) == 2
    assert "--stt" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="--stt"):
        asyncio.run(_voice_start(None, cfg, None, None, None))
    error, detail = _listen(cfg, monkeypatch)
    assert "Settings > Voice" in error["message"] and len(error["message"]) <= OVERLAY_CHARS
    assert "Nothing was sent" in detail

    async def run():
        session = Session(cfg)
        session.media(HEADER.pack(2, 0, 1) + VOICED)
        assert not session.audio and not session.early
        await session.receive(json.dumps({"type": "input.audio.end", "data": {}}))
        assert session.last_error == detail and not session.transcription
        await session.close()

    asyncio.run(run())


def test_mcp_local_planner_override_keeps_the_default_checker_offline(local_setup):
    from letitcook.server.session import Session

    cfg = config_mod.load_config(overrides={"provider": "openai:test"})
    assert cfg.decider == Config.decider
    assert Session(cfg).brain(provider="ollama:vision").decider.name == "local"
    assert cfg.decider == Config.decider


def test_an_explicit_speech_vendor_never_falls_back_to_another_company(local_setup, monkeypatch):
    from letitcook.cli import serve_notes

    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic")
    cfg = config_mod.load_config(overrides={"provider": "deepseek:test", "stt": Config.stt})
    serve_notes(cfg)
    assert cfg.stt == Config.stt
