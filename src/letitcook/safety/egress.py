"""Which providers and deciders a caller may pick (public #957).

An MCP caller can name a provider or a decider for a task (`letitcook_run_task`),
and the session client names the Live provider (`live.start`). Both choose
where screen frames and the microphone go, so the brain checks them against
the user's own configuration instead of taking the caller's word:

- the spec the brain itself runs with (`provider`, `decider`,
  `live_provider`), from the user's config, the environment or the launch
  flags;
- the specs the user lists in `allowed_providers` / `allowed_deciders`
  (user config or environment only: a cloned repo's config cannot add any,
  config.CWD_CONFIG_UNTRUSTED). An entry without a model (`openrouter`)
  allows any model of that vendor, and `*` allows any spec (the user opts
  out of the check);
- local ones that send nothing off this computer: the offline deciders, the
  scripted `fake` provider, and self-hosted servers (Ollama, LM Studio,
  vLLM, OpenAI-compatible, Nemotron) whose configured address is loopback.

Anything else is refused with a ValueError that says what is allowed. It is
never replaced by another backend.
"""

from __future__ import annotations

from ..config import Config, split_spec

# Deciders that never call out: the offline keyword check and the test fake.
OFFLINE_DECIDERS = frozenset({"local", "heuristic", "none", "fake"})


def is_local(kind: str, spec: str, cfg: Config) -> bool:
    """True when `spec` keeps everything on this computer."""
    if kind == "decider":
        vendor, rest = split_spec(spec)
        if vendor in OFFLINE_DECIDERS:
            return True
        if vendor == "structured":
            return bool(rest) and cfg.local_planner(rest)
    return cfg.local_planner(spec)


def _same(spec: str, allowed: str) -> bool:
    if allowed.strip() == "*":
        return True
    vendor, rest = split_spec(spec)
    a_vendor, a_rest = split_spec(allowed)
    if not a_vendor or vendor != a_vendor:
        return False
    return not a_rest or rest == a_rest


def configured(kind: str, cfg: Config) -> list[str]:
    """The specs the user chose for `kind`: provider, decider or live provider."""
    if kind == "decider":
        return [cfg.decider, *cfg.allowed_deciders]
    if kind == "live provider":
        return [cfg.live_provider, *cfg.allowed_providers]
    return [cfg.provider, *cfg.allowed_providers]


def check(kind: str, spec: object, cfg: Config) -> str:
    """`spec` if the user configured it or it is local, else ValueError."""
    if not isinstance(spec, str) or not spec.strip() or len(spec) > 256:
        raise ValueError(f"invalid {kind}")
    spec = spec.strip()
    allowed = [s for s in configured(kind, cfg) if isinstance(s, str) and s.strip()]
    if any(_same(spec, a) for a in allowed) or is_local(kind, spec, cfg):
        return spec
    setting = "allowed_deciders" if kind == "decider" else "allowed_providers"
    raise ValueError(
        f"{kind} {spec!r} is not allowed: a caller can choose only {', '.join(repr(a) for a in allowed)}"
        f" (add others to {setting} in your config) or one that stays on this computer"
    )
