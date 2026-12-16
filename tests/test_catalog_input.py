"""Validate public capability claims and stop reading bad responses early."""

import json

import httpx
import pytest

from letitcook import catalog


@pytest.mark.parametrize("vendor", catalog.CATALOG_VENDORS)
def test_capabilities_must_be_list_items_and_bad_rows_do_not_abort_the_list(vendor):
    group, inputs, outputs, window = catalog._FIELDS[vendor]
    good = {group: {inputs: ["image"], outputs: ["text"]}, "supported_parameters": ["tools"], window: "2048"}
    rows = [
        {"id": "bad", group: "not metadata"},
        {"id": "wrong output", group: {outputs: "no text"}},
        {"id": "no", "tags": "not-vision tool-use", "supported_parameters": "no-tools", group: {inputs: "image"}},
        {"id": "ok", **good},
        *({"id": "invalid", **good, window: size} for size in (-1, True, 0.4, float("inf"), 2**63, "NaN")),
        *({"id": key, **good} for key in (None, 1, ["text"], "  ", "unsafe\nrow", "\ud800")),
    ]
    models = catalog.parse(vendor, {"data": rows})
    assert [(m.id, m.vision, m.tools, m.context) for m in models] == [("no", False, False, 0), ("ok", True, True, 2048)]


@pytest.mark.parametrize("stamp", [-1, True, "0", float("nan"), float("inf"), 2**65])
def test_a_malformed_date_is_never_used_for_a_stale_fallback(tmp_path, stamp):
    path = tmp_path / "models.json"
    path.write_text(json.dumps({"models": [], "fetched_at": stamp}))
    assert catalog._read_cache(path) is None


def test_does_not_drain_oversized_responses_or_replace_the_cache(tmp_path, monkeypatch):
    cfg = catalog.Config(data_dir=str(tmp_path))
    monkeypatch.setattr(catalog, "MAX_BYTES", 256)
    saved = httpx.MockTransport(lambda request: httpx.Response(200, json={"data": [{"id": "saved"}]}))
    catalog.load("vercel", cfg, transport=saved)
    path = catalog.cache_path(cfg, "vercel")
    before = path.read_bytes()

    def data():
        yield b" " * 256
        yield b"X"
        pytest.fail("kept reading past the budget")

    def send(request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(200, content=data())

    response = catalog.load("vercel", cfg, transport=httpx.MockTransport(send), refresh=True)
    assert response.source.startswith("stale cache") and response.models[0].id == "saved"
    assert "larger" in response.source and path.read_bytes() == before


@pytest.mark.parametrize(
    "code,headers",
    [
        (302, {"location": "http://example.org"}),
        (200, {"content-encoding": "gzip"}),
        (200, {"content-length": str(catalog.MAX_BYTES + 1)}),
    ],
)
def test_rejects_invalid_headers_before_reading(code, headers):
    def data():
        pytest.fail("read an unsupported response")
        yield b""

    transport = httpx.MockTransport(lambda request: httpx.Response(code, headers=headers, content=data()))
    with pytest.raises(catalog.CatalogError):
        catalog.fetch("https://example.org/models", transport)
