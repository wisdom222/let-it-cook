"""Typed configuration from TOML + environment + CLI overrides.

Lookup order (later wins): defaults, ~/.config/letitcook/config.toml,
./letitcook.toml, environment (LET_IT_COOK_*), CLI flags. The
working-directory file may not set keys, endpoints or safety settings
(CWD_CONFIG_UNTRUSTED).

API keys are never stored in config. Config only names the environment
variable that holds each key, so `secret-run exec --use NAME` style injection
works without the key touching disk.
"""

from __future__ import annotations

import ipaddress
import math
import os
import sys
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# Present even with no saved keys when the Mac launches its own service.
APP_KEYS_ENV = "LET_IT_COOK_APP_KEYS"

# Shared labels for sharing reviews, planner errors and speech.
VENDOR_NAMES = {
    "openrouter": "OpenRouter",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "gemini": "Gemini",
    "deepseek": "DeepSeek",
    "vercel": "Vercel AI Gateway",
    "typesafe": "Typesafe",
    "groq": "Groq",
    "chatgpt": "OpenAI via Codex",
    "codex": "OpenAI via Codex",
    "ollama": "Ollama",
    "lmstudio": "LM Studio",
    "vllm": "vLLM",
    "local": "Offline",
    "fake": "Demo",
}

# vendor -> env var names tried in order
DEFAULT_KEY_ENVS: dict[str, list[str]] = {
    "openai": ["OPENAI_API_KEY"],
    "anthropic": ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"],
    "gemini": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
    "openrouter": ["OPENROUTER_API_KEY"],
    "deepseek": ["DEEPSEEK_API_KEY"],
    "vercel": ["AI_GATEWAY_API_KEY"],
    "openai-compatible": ["OPENAI_COMPATIBLE_API_KEY"],
    "ollama": ["OLLAMA_API_KEY"],
    "deepgram": ["DEEPGRAM_API_KEY"],
    "typesafe": ["TYPESAFE_API_KEY"],
    "dashscope": ["DASHSCOPE_API_KEY"],
    # Bearer key of a dexter-server started with DEXTER_SERVER_KEY (optional).
    "dexter": ["LET_IT_COOK_DEXTER_KEY"],
}

DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openrouter": "https://openrouter.ai/api/v1",
    "deepseek": "https://api.deepseek.com",
    "vercel": "https://ai-gateway.vercel.sh/v1",
    "ollama": "http://localhost:11434/v1",
    "lmstudio": "http://localhost:1234/v1",
    "vllm": "http://localhost:8000/v1",
    "openai-compatible": "http://localhost:8000/v1",
    # Local Whisper server for speech-to-text (README: Voice that stays on your Mac). Loopback only:
    # audio/stt.py refuses any other host.
    "whisper-local": "http://127.0.0.1:8178/v1",
}

MAX_CONFIG_BYTES = 1024 * 1024
CWD_CONFIG = Path("letitcook.toml")
CONFIG_PATHS = [
    Path.home() / ".config" / "letitcook" / "config.toml",
    CWD_CONFIG,
]
# A cloned project can only tune encoding, speech language and timing, or
# hide more apps. Future options require a trusted source by default.
CWD_CONFIG_ALLOWED = frozenset({"exclude_bundle_ids", "stt_language", "live_silence_ms", "ring_size", "jpeg_quality"})


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    # "[::1]" as written in a URL, "localhost." as a fully qualified name.
    name = host.strip("[]").lower().rstrip(".")
    if name == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        return False  # any other name may resolve off this Mac
    # ::ffff:127.0.0.1 is 127.0.0.1 (Python 3.11's is_loopback says no).
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def ws_proxy(url: str) -> bool | None:
    """`proxy=` for websockets' connect: None (direct) for a loopback host, so
    a local server never sends its key and frames through a proxy (as the
    httpx clients and dexter do); True (the system proxy) otherwise."""
    return None if _is_loopback(urlsplit(url).hostname) else True


def check_base_url(vendor: str, url: str) -> None:
    """Raise ValueError for a provider URL that would leak keys or screenshots.

    Keys and frames go to this URL. Credentials in the URL end up in logs, and
    cleartext http to another host sends both over the network unencrypted.
    The error never echoes the URL, which may hold a credential.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname
        _ = parts.port  # raises on a malformed port
    except ValueError:
        raise ValueError(f"base URL for {vendor!r} is not a valid URL") from None
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError(f"base URL for {vendor!r} must not contain credentials")
    if parts.scheme not in ("http", "https") or not host:
        raise ValueError(f"base URL for {vendor!r} must be an http:// or https:// URL")
    cleartext_ok = os.environ.get("LET_IT_COOK_ALLOW_CLEARTEXT_BASE_URL") == "1"
    if parts.scheme == "http" and not _is_loopback(host) and not cleartext_ok:
        raise ValueError(
            f"base URL for {vendor!r} uses cleartext http:// to {host!r}, which would send keys and screenshots "
            "unencrypted; use https://, an SSH tunnel to a local port, or set LET_IT_COOK_ALLOW_CLEARTEXT_BASE_URL=1"
        )


# Turn limits when the user has not set max_turns. Drive tasks often need
# more than six turns: 4 of 14 real Drive runs stopped at 6 before finishing.
# The repeat detector and Esc twice still stop a run that goes nowhere.
DEFAULT_MAX_TURNS = 6
DRIVE_MAX_TURNS = 10


@dataclass
class Config:
    provider: str = "openrouter:google/gemini-3.1-flash-lite"
    decider: str = "openai:gpt-6-luna"
    dry_run: bool = True

    # capture
    max_edge: int = 1280
    fps: float = 4.0
    jpeg_quality: int = 70
    change_threshold: float = 1.5  # mean abs diff (0..255) on a small gray thumbnail
    heartbeat_s: float = 2.0  # keep a frame at least this often even if unchanged
    ring_size: int = 8
    display: int = 0  # 0 = display under the cursor, else CGDirectDisplayID index (1-based)
    exclude_bundle_ids: list[str] = field(default_factory=list)

    # brain
    # 0: the mode's default, DRIVE_MAX_TURNS in Drive (and a live terminal
    # run), DEFAULT_MAX_TURNS otherwise. Any other value, from the config
    # file, LET_IT_COOK_MAX_TURNS or --max-turns, is used in every mode.
    max_turns: int = 0
    max_seconds: float = 120.0
    max_tokens: int = 600
    frames_per_turn: int = 1
    app_response_timeout_s: float = 1.5
    coordinate_space: str = "auto"  # how the planner writes X Y: auto (per provider) | pixels | norm1000

    # safety
    risk_threshold: float = 0.6  # normalized 0..1; at or above needs confirmation
    risk_timeout_s: float = 2.5
    risk_check: str = "mutating"  # "mutating" | "off"
    # First tier of the risk check: `press #N` on, or `type #N` of one plain
    # line into, an ordinary named text field of the accessibility table
    # skips the decider call; pixel lines never do (docs/safety.md layer 4).
    # False: every mutating command waits for the decider.
    risk_fast_path: bool = True
    # Optional prompts for risky actions. Required reviews and denials always apply. Only the app
    # that started this brain can turn it off per session (session.create
    # `confirmations: false`); other clients can only turn it on.
    confirmations: bool = True
    # Providers and deciders an MCP caller (letitcook_run_task) or the client's
    # live.start may choose besides `provider`, `decider` and `live_provider`
    # (safety/egress.py). Local ones are always allowed. An entry without a
    # model ("openrouter") allows any model of that vendor.
    allowed_providers: list[str] = field(default_factory=list)
    allowed_deciders: list[str] = field(default_factory=list)
    # Drive mode (real mouse and keyboard) for clients other than the app
    # that started this brain. Off: their drive_consent is ignored. The app
    # that started the brain sets it per session (public #958).
    drive_allowed: bool = False

    # pointer lane: the planner writes `point "Click the Apply button"` and a
    # pointer model does the mouse work. Off unless set. LET_IT_COOK_POINTER and
    # LET_IT_COOK_DEXTER_URL set these from the environment.
    pointer: str = ""  # "" | "dexter" | "dexter:ws://host:port/ws"
    dexter_url: str = ""
    pointer_max_seconds: float = 20.0
    # When the screen does not show the effect, Dexter presses again. Cap it.
    pointer_max_presses: int = 2
    # "x0,y0,x1,y1" in frame pixels (with a target app the frame is the app
    # crop, so these are crop-relative): refuse any frame lit outside this box
    # (privacy.check). For benches and tests against one fixture app.
    pointer_guard_box: str = ""
    # ws:// to a host that is not this Mac is refused unless this is set.
    dexter_allow_cleartext: bool = False

    # voice
    stt: str = "openai:gpt-4o-mini-transcribe"  # "whisper-local" keeps the audio on this Mac
    # Spoken language as an ISO 639-1 code ("es", "fr", "pt-BR" -> "pt"); ""
    # = detect. Sent to the transcription call and named in the planner prompt.
    stt_language: str = ""
    partial_every_s: float = 1.0
    # Start transcribing in the pause before push to talk is released (or the
    # VAD closes an utterance), so the transcript is ready sooner
    # (audio/early.py). "auto": only when speech-to-text stays on this
    # computer; "on": any vendor (a cloud service may be called twice); "off".
    stt_early: str = "auto"

    # live mode (README: Live mode)
    live_provider: str = "gemini-live:gemini-4-live"
    grounder: str = "gemini-computer-use:gemini-3.5-flash-lite"  # "" = AX only
    live_silence_ms: int = 300  # end-of-speech silence before the live model answers

    # ChatGPT plan (provider "chatgpt:"): runs the user's own Codex CLI. Off
    # unless that provider is picked. "" = find a trusted `codex` in the usual
    # install folders, then absolute PATH folders; else an absolute path. Never
    # installed or downloaded by Let it Cook, and never set by ./letitcook.toml.
    codex_bin: str = ""
    codex_effort: str = "low"  # reasoning effort per planner turn; "" = the model's default

    # Ollama: thinking is off by default so thinking models
    # answer with command lines fast. [ollama] think = true keeps it on for
    # every model; think = ["qwen3-vl:8b"] keeps it on for those models only.
    ollama: dict[str, Any] = field(default_factory=dict)
    # OpenAI-compatible servers (openai-compatible, lmstudio, vllm, and
    # ollama with thinking kept on): sent as `reasoning_effort` when set, e.g.
    # "none" to turn thinking off on a server that thinks by default. "" =
    # not sent. OpenRouter, DeepSeek and Vercel never send it.
    reasoning_effort: str = ""

    # storage
    runs_dir: str = "runs"
    log_sessions: bool = False  # serve: write one JSONL timing log per app session to runs_dir
    data_dir: str = str(Path.home() / ".letitcook")
    # Per-app notes (data_dir/app-notes.json, `let-it-cook notes`): sent to the
    # model only for the app they are written for. False: never sent. A
    # client can turn them off per session (session.create `app_notes: false`).
    app_notes: bool = True

    key_envs: dict[str, list[str]] = field(default_factory=lambda: {k: list(v) for k, v in DEFAULT_KEY_ENVS.items()})
    base_urls: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_BASE_URLS))
    # Only the loader records explicit choices. A key in the environment
    # doesn't imply permission to send a local planner's audio or frames.
    named: set[str] = field(default_factory=set, init=False, repr=False, compare=False)
    kept_local: list[str] = field(default_factory=list, init=False, repr=False, compare=False)

    # ---- secrets (never stored, read from env at call time) ----
    def api_key(self, vendor: str) -> str | None:
        return os.environ.get(name) if (name := self.api_key_source(vendor)) else None

    def api_key_source(self, vendor: str) -> str | None:
        """Name of the env var that supplies the key (never the value)."""
        for name in self.key_envs.get(vendor, []):
            if os.environ.get(name):
                return name
        return None

    def base_url(self, vendor: str) -> str:
        url = self.base_url_unchecked(vendor)
        if url:
            check_base_url(vendor, url)
        return url

    def base_url_unchecked(self, vendor: str) -> str:
        """The configured URL before check_base_url. Only for callers with a
        stricter check of their own (whisper-local: loopback only, in
        audio/stt.loopback_url)."""
        env = os.environ.get(f"LET_IT_COOK_{vendor.upper().replace('-', '_')}_BASE_URL")
        return (env or self.base_urls.get(vendor) or "").rstrip("/")

    def local_planner(self, spec: str) -> bool:
        return self.loopback_planner(spec) and not cloud_model(spec)

    def loopback_planner(self, spec: str) -> bool:
        """A cloud tag on a local server grants no access to other hosted services."""
        vendor, _ = split_spec(spec)
        if vendor == "fake":
            return True
        if vendor not in SELF_HOSTED:
            return False
        try:
            url = self.base_url(vendor)
        except ValueError:
            return False
        if not url and vendor == "nemotron":
            url = "http://127.0.0.1:8000/v1"
        return _is_loopback(urlsplit(url).hostname)

    def ollama_think(self, model: str) -> bool:
        """True when config keeps Ollama thinking on for `model`."""
        think = self.ollama.get("think", False)
        if isinstance(think, list):
            return model in think
        return think is True

    def set_key_env(self, vendor: str, env_name: str) -> None:
        _key_names(vendor, [env_name])
        envs = self.key_envs.setdefault(vendor, [])
        if env_name in envs:
            envs.remove(env_name)
        envs.insert(0, env_name)

    @property
    def ptt_disabled(self) -> bool:
        return split_spec(self.stt)[0] == "off"

    def turns_for(self, mode: str) -> int:
        """The turn limit for a run in `mode` (dry-run, background, drive,
        guide). The user's own max_turns wins; otherwise Drive gets more
        turns than the other modes."""
        if self.max_turns > 0:
            return self.max_turns
        return DRIVE_MAX_TURNS if mode == "drive" else DEFAULT_MAX_TURNS

    def public_dict(self) -> dict[str, Any]:
        """Numeric tuning values and switches only. Omit endpoints, paths and free text."""
        return {k: v for k, v in vars(self).items() if isinstance(v, (int, float))}


class ConfigError(ValueError):
    """A setting cannot be read or used safely."""


_NAMES = frozenset(f.name for f in fields(Config) if f.init)
CWD_CONFIG_UNTRUSTED = (_NAMES | {"keys"}) - CWD_CONFIG_ALLOWED


def _key_names(vendor, names):
    from .redact import remember_env

    if (
        not isinstance(vendor, str)
        or not vendor.strip()
        or not isinstance(names, list)
        or not all(isinstance(n, str) and n.isascii() and n.isidentifier() for n in names)
    ):
        raise ConfigError("Use an environment variable name in keys or a list of names in key_envs")
    for name in names:
        remember_env(name)
    return list(names)


def risk_threshold(value, name="risk_threshold") -> float:
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ConfigError(f"{name} must be a fraction between 0 and 1. Use 0.6 for 60%.")
    return float(value)


def _number(name: str, raw) -> float:
    try:
        value = float(raw)
    except (OverflowError, ValueError):
        raise ConfigError(f"{name} must be a number") from None
    if not math.isfinite(value):
        raise ConfigError(f"{name} must be a finite number")
    return value


def _checked(key: str, current: Any, value: Any) -> Any:
    """TOML integers can set floating-point fields. Booleans are separate."""
    if key == "risk_threshold":
        return risk_threshold(value)
    if isinstance(current, float) and type(value) in (float, int):
        return _number(key, value)
    if isinstance(current, list):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(f"config {key!r} must be a list of strings")
    elif type(current) is not type(value):
        expected = {bool: "a boolean", int: "an integer", float: "a number", str: "a string"}
        raise ConfigError(f"config {key!r} must be {expected[type(current)]}")
    return value


def _checked_ollama(value: Any) -> dict[str, Any]:
    """[ollama] table: think = true | false | ["model", ...]."""
    if not isinstance(value, dict):
        raise ConfigError("config 'ollama' must be a table")
    think = value.get("think", False)
    if not (isinstance(think, bool) or (isinstance(think, list) and all(isinstance(m, str) for m in think))):
        raise ConfigError("config 'ollama.think' must be true, false or a list of model names")
    if value.keys() - {"think"}:
        raise ConfigError("config 'ollama' has unknown keys. Only 'think' is supported.")
    return dict(value)


def _apply(cfg: Config, data: dict[str, Any], *, project=False) -> None:
    skipped = []
    for original, value in data.items():
        key = original.replace("-", "_")
        if project and key not in CWD_CONFIG_ALLOWED:
            if key in CWD_CONFIG_UNTRUSTED:
                skipped.append(original)
            continue
        if key in ("keys", "base_urls", "key_envs"):
            if not isinstance(value, dict):
                raise ConfigError(f"config {key!r} must be a table")
            if key == "keys":
                for vendor, env_name in value.items():
                    cfg.set_key_env(vendor, env_name)
            elif key == "key_envs":
                cfg.key_envs = {v: _key_names(v, names) for v, names in value.items()}
                cfg.named.add(key)
            elif all(isinstance(url, str) for url in value.values()):
                cfg.base_urls.update(value)
            else:
                raise ConfigError("config 'base_urls' must be a table of strings")
        elif key == "ollama":
            cfg.ollama.update(_checked_ollama(value))
        elif key in _NAMES:
            value = _checked(key, getattr(cfg, key), value)
            if project and key == "exclude_bundle_ids":
                value = list(dict.fromkeys(cfg.exclude_bundle_ids + value))
            setattr(cfg, key, value)
            cfg.named.add(key)
    if skipped:
        print(
            f"warning: ignoring {', '.join(skipped)} from ./letitcook.toml (use the user config or --config)",
            file=sys.stderr,
            flush=True,
        )


def _coerce(current: Any, raw: str, env: str) -> Any:
    if isinstance(current, bool):
        token = raw.strip().lower()
        if token in ("1", "true", "yes", "on"):
            return True
        if token in ("0", "false", "no", "off"):
            return False
        raise ConfigError(f"{env} must be a boolean such as true or false")
    if isinstance(current, int):
        try:
            return int(raw)
        except ValueError:
            raise ConfigError(f"{env} must be an integer") from None
    if isinstance(current, float):
        value = _number(env, raw)
        return risk_threshold(value, env) if env == "LET_IT_COOK_RISK_THRESHOLD" else value
    if isinstance(current, list):
        return [p.strip() for p in raw.split(",") if p.strip()]
    return raw


def load_config(path: str | Path | None = None, overrides: dict[str, Any] | None = None) -> Config:
    cfg = Config()
    paths = [Path(path).expanduser()] if path is not None else CONFIG_PATHS
    for p in paths:
        try:
            if not p.is_file():
                if path is None:
                    continue
                if p.exists():
                    raise ValueError("expected a regular file")
            with p.open("rb") as source:
                raw = source.read(MAX_CONFIG_BYTES + 1)
            if len(raw) > MAX_CONFIG_BYTES:
                raise ValueError("settings file too large (1 MiB maximum)")
            data = tomllib.loads(raw.decode("utf-8-sig"))
            _apply(cfg, data, project=path is None and p == CWD_CONFIG)
        except (OSError, ValueError) as exc:
            detail = exc.strerror if isinstance(exc, OSError) else str(exc)
            raise ConfigError(f"cannot read config {p}: {detail}") from exc
    for f in fields(cfg):
        if not f.init:
            continue
        env = f"LET_IT_COOK_{f.name.upper()}"
        raw = os.environ.get(env)
        if raw is not None and not isinstance(getattr(cfg, f.name), dict):
            setattr(cfg, f.name, _coerce(getattr(cfg, f.name), raw, env))
            cfg.named.add(f.name)
    if overrides:
        _apply(cfg, {k: v for k, v in overrides.items() if v is not None})
    # Path("") is the current directory. Only store notes, tasks or logs
    # there if the user chose it explicitly (e.g. ".").
    if not cfg.data_dir.strip():
        raise ConfigError("data_dir cannot be blank (check LET_IT_COOK_DATA_DIR or the config file)")
    if not cfg.runs_dir.strip():
        raise ConfigError("runs_dir cannot be blank (check --runs-dir, LET_IT_COOK_RUNS_DIR or the config file)")
    # A zero-length deque silently drops every frame. A turn needs at least one.
    if not 1 <= cfg.ring_size <= sys.maxsize:
        raise ConfigError(
            f"ring_size must be between 1 and {sys.maxsize} (check LET_IT_COOK_RING_SIZE or the config file)"
        )
    if cfg.max_turns < 0:
        raise ConfigError(
            "max_turns must be 0 (the mode's default) or more "
            "(check --max-turns, LET_IT_COOK_MAX_TURNS or the config file)"
        )
    if cfg.frames_per_turn < 1:
        raise ConfigError("frames_per_turn must be at least 1 (check LET_IT_COOK_FRAMES_PER_TURN or the config file)")
    early = str(cfg.stt_early or "auto").strip().lower()
    if early not in ("auto", "on", "off"):
        raise ConfigError("stt_early must be auto, on or off (check LET_IT_COOK_STT_EARLY or the config file)")
    cfg.stt_early = early
    if cfg.loopback_planner(cfg.provider):
        if "decider" not in cfg.named:
            cfg.kept_local.append(f"using the offline safety check instead of {cfg.decider} with {cfg.provider}")
            cfg.decider = "local"
        if "stt" not in cfg.named:
            cfg.kept_local.append(f"voice will not go to {cfg.stt}. Choose speech in Settings > Voice or pass --stt.")
            cfg.stt = "off"
    return cfg


def split_spec(spec: str) -> tuple[str, str]:
    """ "openrouter:google/gemini-2.5-flash" -> ("openrouter", "google/gemini-2.5-flash")."""
    vendor, sep, rest = spec.partition(":")
    if not sep:
        return vendor.strip().lower(), ""
    return vendor.strip().lower(), rest.strip()


SELF_HOSTED = {"openai-compatible", "ollama", "lmstudio", "vllm", "nemotron"}
KEYLESS = SELF_HOSTED | {
    "local",
    "heuristic",
    "none",
    "fake",
    "off",
    "whisper-local",
    "chatgpt",
    "codex",
    "parakeet",
    "canary",
    "whisper",
    "sensevoice",
}
SERVICES = {
    "openai-decisions": "openai",
    "decisions": "openai",
    "jev": "typesafe",
    "claude": "anthropic",
    "google": "gemini",
    "gemini-live": "gemini",
    "gemini-computer-use": "gemini",
    "openai-responses": "openai",
    "openai-realtime": "openai",
    "realtime": "openai",
    "qwen": "dashscope",
    "qwen-omni": "dashscope",
}


def service(spec: str) -> tuple[str, str]:
    """Resolve the endpoint behind a provider, checker or voice alias."""
    vendor, model = split_spec(spec)
    if vendor == "structured":
        vendor, model = split_spec(model)
    if vendor in {"jev", "typesafe"} and model.startswith("openrouter:"):
        return split_spec(model)
    return SERVICES.get(vendor, vendor), model


def cloud_model(spec: str) -> bool:
    """Ollama can forward a cloud tag through a compatible local endpoint."""
    vendor, model = service(spec)
    model = model.lower()
    return vendor in SELF_HOSTED and (model == "cloud" or model.endswith((":cloud", "-cloud")))


def key_vendor(spec: str) -> str | None:
    vendor, _ = service(spec)
    return None if vendor in KEYLESS else vendor
