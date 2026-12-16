"""Live model catalogs (OpenRouter, Vercel AI Gateway) filtered to models that
can drive Let it Cook: they take images and call tools.

The catalog request is a plain GET of the public model list: no key, no
cookie, no prompt, no screen. It goes to the same host as the provider
(`config.base_url(vendor) + "/models"`), with a client of its own so no
default header of the model clients can ride along. The result is cached in
the profile folder (`data_dir/catalog/<vendor>.json`) with its fetch date for
24 hours; when the network fails, the cache is used whatever its age and its
date is shown.

`tested_models.json` (committed next to this file) lists the models that
passed the Let it Cook benchmark (item 395); they are marked "tested with
Let it Cook".
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from .config import Config

_FIELDS = {
    "openrouter": ("architecture", "input_modalities", "output_modalities", "context_length"),
    "vercel": ("modalities", "input", "output", "context_window"),
}
CATALOG_VENDORS = tuple(_FIELDS)
TTL_S = 24 * 3600
TIMEOUT = httpx.Timeout(15.0)
USER_AGENT = "letitcook-catalog/1"
TESTED_FILE = Path(__file__).with_name("tested_models.json")
MAX_BYTES = 16 * 1024 * 1024  # a model list, not a download


class CatalogError(RuntimeError):
    pass


@dataclass
class Model:
    id: str
    name: str
    vision: bool
    tools: bool
    context: int
    tested: bool = False

    def __post_init__(self):
        # The cache uses the same checks as the network, including strict
        # booleans ("false" would pass both capability filters by truthiness).
        if not (
            isinstance(self.id, str)
            and self.id.strip()
            and self.id.isprintable()
            and isinstance(self.name, str)
            and self.name.isprintable()
            and type(self.context) is int
            and 0 <= self.context < 2**63
            and type(self.vision) is bool
            and type(self.tools) is bool
        ):
            raise ValueError("invalid model")


@dataclass
class Catalog:
    vendor: str
    models: list[Model]
    fetched_at: float  # epoch seconds
    source: str  # network, cache or stale cache, plus any fetch or write failure

    @property
    def date(self) -> str:
        return datetime.fromtimestamp(self.fetched_at, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    def filtered(self, *, vision: bool = False, tools: bool = False) -> list[Model]:
        return [m for m in self.models if (m.vision or not vision) and (m.tools or not tools)]


# ------------------------------------------------------------------ parsing
def _has(values, capability):
    return isinstance(values, list) and capability in values


def parse(vendor: str, body: Any) -> list[Model]:
    data = body.get("data") if isinstance(body, dict) else None
    if vendor not in _FIELDS or not isinstance(data, list):
        raise CatalogError(f"{vendor} catalog: no model list in the answer")
    group, inputs, outputs, window = _FIELDS[vendor]
    gateway = vendor == "vercel"
    out = []
    for entry in data:
        if not isinstance(entry, dict) or (gateway and entry.get("type", "language") != "language"):
            continue
        mods = entry.get(group, {})
        if not isinstance(mods, dict) or (outputs in mods and not _has(mods[outputs], "text")):
            continue
        tags = entry.get("tags") if gateway else None
        key = entry.get("id")
        size = entry.get(window, 0)
        try:
            out.append(
                Model(
                    key,
                    entry.get("name") or key,
                    _has(mods.get(inputs), "image") or _has(tags, "vision"),
                    _has(entry.get("supported_parameters"), "tools") or _has(tags, "tool-use"),
                    int(size) if isinstance(size, str) and size.isdecimal() else size,
                )
            )
        except ValueError:
            continue
    return sorted(out, key=lambda m: m.id)


# ------------------------------------------------------------------- tested
def tested_ids(vendor: str, path: Path | None = None) -> set[str]:
    try:
        data = json.loads((path or TESTED_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return set()
    models = data.get("models") if isinstance(data, dict) else None
    ids = models.get(vendor) if isinstance(models, dict) else None
    return {i for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()


# -------------------------------------------------------------------- fetch
def catalog_url(vendor: str, cfg: Config) -> str:
    if vendor not in CATALOG_VENDORS:
        raise CatalogError(f"no public catalog for {vendor!r}; pick one of: {', '.join(CATALOG_VENDORS)}")
    return f"{cfg.base_url(vendor)}/models"


def fetch(url: str, transport: httpx.BaseTransport | None = None) -> Any:
    """Read a bounded public list with no credentials or shared cookies."""
    host = httpx.URL(url).host
    headers = {"user-agent": USER_AGENT, "accept": "application/json", "accept-encoding": "identity"}
    with (
        httpx.Client(timeout=TIMEOUT, transport=transport, trust_env=False) as client,
        client.stream("GET", url, headers=headers) as resp,
    ):
        if not resp.is_success:
            raise CatalogError(f"HTTP {resp.status_code} from {host}")
        if resp.headers.get("content-encoding", "identity").lower() != "identity":
            raise CatalogError(f"unexpected catalog encoding from {host}")
        too_big = f"catalog from {host} is larger than {MAX_BYTES // 2**20} MB"
        size = resp.headers.get("content-length", "0")
        if len(size) > 19 or (size.isdecimal() and int(size) > MAX_BYTES):
            raise CatalogError(too_big)
        body = bytearray()
        for block in resp.iter_bytes():
            if len(body) + len(block) > MAX_BYTES:
                raise CatalogError(too_big)
            body.extend(block)
        try:
            return json.loads(body)
        except (ValueError, RecursionError):
            raise CatalogError(f"catalog from {host} is not JSON") from None


def cache_path(cfg: Config, vendor: str) -> Path:
    return Path(cfg.data_dir).expanduser() / "catalog" / f"{vendor}.json"


def _read_cache(path: Path) -> tuple[float, list[Model]] | None:
    try:
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        data = json.loads(path.read_bytes())
        stamp, rows = data["fetched_at"], data["models"]
        # A valid Unix date, representable by datetime (through year 9999).
        if type(stamp) not in (int, float) or not 0 <= stamp < 253402300799 or not isinstance(rows, list):
            return None
        return stamp, [Model(**row) for row in rows]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


def _write_cache(path: Path, fetched_at: float, models: list[Model]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [{k: v for k, v in vars(m).items() if k != "tested"} for m in models]
    data = json.dumps({"fetched_at": fetched_at, "models": rows}, ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) > MAX_BYTES:
        raise OSError("catalog cache too large")
    # Concurrent refreshes need separate files.
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(data)
        os.replace(tmp.name, path)
    except OSError:
        Path(tmp.name).unlink(missing_ok=True)
        raise


def load(
    vendor: str,
    cfg: Config,
    *,
    refresh: bool = False,
    now: Callable[[], float] = time.time,
    transport: httpx.BaseTransport | None = None,
    tested_path: Path | None = None,
) -> Catalog:
    """The catalog for `vendor`: from the cache when under 24 h old (unless
    `refresh`), else from the network, else the stale cache with its date."""
    url = catalog_url(vendor, cfg)
    path = cache_path(cfg, vendor)
    cached = _read_cache(path)
    t = now()
    if cached and not refresh and 0 <= t - cached[0] < TTL_S:
        cat = Catalog(vendor, cached[1], cached[0], "cache")
    else:
        try:
            models = parse(vendor, fetch(url, transport))
        except (CatalogError, httpx.HTTPError) as exc:
            reason = str(exc) if isinstance(exc, CatalogError) else type(exc).__name__
            if not cached:
                raise CatalogError(
                    f"could not fetch the {vendor} catalog ({reason}) and there is no cached copy"
                ) from None
            cat = Catalog(vendor, cached[1], cached[0], f"stale cache (network failed: {reason})")
        else:
            cat = Catalog(vendor, models, t, "network")
            try:
                _write_cache(path, t, models)
            except OSError:
                cat.source = "network (cache write failed)"
    tested = tested_ids(vendor, tested_path)
    for m in cat.models:
        m.tested = m.id in tested
    return cat


def to_json(cat: Catalog, models: list[Model]) -> dict[str, Any]:
    """Shape the app reads (`let-it-cook models --json`)."""
    return {
        "vendor": cat.vendor,
        "fetched_at": cat.date,
        "source": cat.source,
        "models": [vars(m).copy() for m in models],
    }
