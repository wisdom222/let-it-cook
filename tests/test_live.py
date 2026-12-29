"""Live mode: offline tests (fake backend, local session, no network)."""

import array
import asyncio
import base64
import json
import math
from io import BytesIO
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from letitcook.capture.ring import FrameRing
from letitcook.config import Config
from letitcook.decide.base import Answer
from letitcook.decide.local import LocalDecider
from letitcook.elements import ElementStore
from letitcook.live import Resolver, make_backend, match_ax
from letitcook.live.agent import INTERRUPTED, LiveAgent, voiced
from letitcook.live.base import LiveEvent, Usage, resample_pcm16
from letitcook.live.fake import FakeLiveBackend
from letitcook.live.gemini import GeminiLiveBackend, usage_from
from letitcook.live.openai import OpenAIRealtimeBackend
from letitcook.live.openai import usage_from as oa_usage
from letitcook.live.qwen import QwenOmniBackend
from letitcook.live.resolve import ProviderGrounder
from letitcook.providers.base import Delta
from letitcook.server.session import HEADER, Session
from letitcook.types import Frame
from test_task_note_ack import session as mac_session

FIXTURE = [
    dict(role="AXStaticText", value="Fixture", x=907, y=526, w=54, h=20),
    dict(role="AXTextField", placeholder="Search", id="search-field", x=907, y=558, w=259, h=20),
    dict(role="AXButton", label="Search", id="search-button", x=1172, y=558, w=57, h=20),
    dict(role="AXStaticText", id="result-label", value="Results for Jev", x=907, y=590, w=120, h=15),
    dict(role="AXButton", title="Jev result 1", id="result-1", x=907, y=612, w=90, h=16),
    dict(role="AXButton", title="Jev result 2", id="result-2", x=907, y=632, w=90, h=16),
    dict(role="AXButton", title="Jev result 3", id="result-3", x=907, y=652, w=90, h=16),
]


def tone(seconds, amp=0.3, rate=24000):
    a = array.array(
        "h", (int(amp * 32767 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(int(seconds * rate)))
    )
    return a.tobytes()


def silence(seconds, rate=24000):
    return b"\0" * (int(seconds * rate) * 2)


def jpeg(w=1280, h=831):
    b = BytesIO()
    Image.new("RGB", (w, h), "black").save(b, "JPEG")
    return b.getvalue()


def test_match_ax_targets_and_ordinals():
    get = lambda t: (match_ax(t, FIXTURE) or ({},))[0].get("id")  # noqa: E731
    assert get("search field") == "search-field"
    assert get("the Search button") == "search-button"
    assert get("second result") == "result-2"
    assert get("the second result in the list") == "result-2"
    assert get("last result") == "result-3"
    assert get("send button") is None


@pytest.mark.parametrize(
    "request_text, title, role",
    [
        ("the Search button", "Search", "AXButton"),
        ("Search field", "Search", "AXTextField"),
        ("Click the Save button", "Save", "AXButton"),
        ("the Cancel button", "Cancel", "AXButton"),
        ("搜索按钮", "搜索", "AXButton"),
        ("搜索框", "搜索", "AXTextField"),
        ("请点击保存按钮", "保存", "AXButton"),
        ("請點按「拷貝」按鈕", "拷貝", "AXButton"),
        ("点按上载按钮", "上载", "AXButton"),
        ("取消", "取消", "AXButton"),
        ("點擊搜尋按鈕", "搜尋", "AXButton"),
        ("搜尋輸入框", "搜尋", "AXTextField"),
        ("儲存按鈕", "儲存", "AXButton"),
        ("取消按鈕", "取消", "AXButton"),
        ("提交订单按钮", "提交订单", "AXButton"),
        ("Search 2 button", "Search 2", "AXButton"),
        ("移到废纸篓", "移到废纸篓", "AXButton"),
        ("Archive", "Archive", "AXButton"),
    ],
)
def test_visible_name_precedes_similar_controls(request_text, title, role):
    wanted = dict(FIXTURE[1], role=role, title=title, y=200)
    near = dict(wanted, title=title + " As", y=20, layer="menu")
    if title in ("Search", "搜索", "搜尋"):
        near.update(title=title, role="AXButton" if role == "AXTextField" else "AXTextField")
    assert match_ax(request_text, [near, wanted]) == (wanted, 1.0)


def test_live_rejects_similar_labels_when_an_explicit_target_is_unavailable():
    other = dict(FIXTURE[2], label="Save As")
    for reason in (dict(enabled=False), dict(inexact=True), dict(h=0)):
        assert match_ax("Save button", [other, dict(other, label="Save", **reason)]) is None
    assert match_ax("Save button", [other]) is None
    assert match_ax("保存2按钮", [dict(other, label="2")]) is None
    assert match_ax("Search button", [FIXTURE[1]]) is None
    assert match_ax("Archive", [dict(FIXTURE[1], value="Archive")]) is None


@pytest.mark.parametrize("label,role", [("Copy Link", "AXLink"), ("Open Menu", "AXMenuItem"), ("New Tab", "AXTab")])
def test_live_role_word_can_be_part_of_a_button_title(label, role):
    async def run():
        button = dict(FIXTURE[2], title=label)
        similar = dict(FIXTURE[1], role=role, title=label.split()[0] + " All")
        r = Resolver(AsyncMock(return_value=[similar, button]), None, FrameRing())
        assert (await r.find(label, wait_s=0)).role == "AXButton"
        assert (await r.find("click the " + label, wait_s=0)).role == "AXButton"
        similar["title"] = label.split()[0]
        assert not await r.find(label, wait_s=0)
        assert (await r.find(f'"{label}" button', wait_s=0)).role == "AXButton"

    asyncio.run(run())


@pytest.mark.parametrize("phrase", ["the searchbox", "Search field", "search box", "搜索框", "搜尋框"])
def test_live_native_search_role_works_with_a_custom_placeholder(phrase):
    field = dict(FIXTURE[1], role="AXSearchField", placeholder="Filter Messages")
    other = dict(FIXTURE[1], placeholder="Title")
    assert match_ax(phrase, [other]) is None
    assert match_ax(phrase, [other, field]) == (field, 1.0)
    assert match_ax(phrase, [other, dict(field, enabled=False)]) is None
    assert match_ax(phrase, [field, dict(field, y=200)]) is None


@pytest.mark.parametrize(
    "request_text, other",
    [
        ("Save button", {"title": "Delete"}),
        ("搜索按钮", {"title": "删除"}),
        ("Save", {"title": "Save As"}),
        ("Send", {"title": "Resend"}),
        ("Pay", {"title": "Payment settings"}),
        ("Archive", {"title": "Cancel", "id": "archive"}),
        ("Edit invoice 18", {"title": "Edit invoice 17"}),
        ("Folder 1", {"title": "Folder 10"}),
        ("second tab", {"role": "AXTab", "title": "Only tab"}),
        ("Report", {"title": "Report", "role": "AXTextField", "enabled": False}),
        ("Search field", {"title": "Search", "role": "AXButton"}),
    ],
)
def test_missing_live_target_cannot_default_to_the_only_control(request_text, other):
    async def run():
        query = AsyncMock(return_value=[dict(FIXTURE[2], **other)])
        resolver = Resolver(query, None, FrameRing(), LocalDecider())
        assert await resolver.find(request_text, wait_s=0) is None
        query.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize(
    "request_text, expected",
    [
        ("second result", 2),
        ("the first result in the list", 1),
        ("7th result", 7),
        ("10th button", 10),
        ("第六个按钮", 6),
        ("第2個按鈕", 2),
        ("第二个结果", 2),
        ("最后一个结果", 10),
        ("最後一個結果", 10),
        ("第十項結果", 10),
        ("third result", None),
        ("eleventh result", None),
        ("button", None),
        ("按钮", None),
    ],
)
def test_live_ordinals_count_visible_disabled_rows_but_never_press_them(request_text, expected):
    rows = [dict(FIXTURE[2], title=f"Result {i} 结果 結果", y=i * 28, enabled=i != 3) for i in range(10, 0, -1)]
    found = match_ax(request_text, rows + [FIXTURE[3]])
    assert (found[0]["y"] // 28 if found else None) == expected


@pytest.mark.parametrize(
    "case",
    [
        "good",
        "scores",
        "none",
        "bad-name",
        "bad-kind",
        "twice",
        "tie",
        "bool",
        "nan",
        "large",
        "negative",
        "string",
        "unknown",
        "contradiction",
        "missing",
        "weak",
        "empty",
        "unscored",
    ],
)
def test_live_chooser_requires_one_supported_choice(case):
    async def decide(questions):
        first, other, none = questions[0].options
        a = Answer("target", "choice", choice=first, confidence=0.85)
        if case in {"scores", "tie", "contradiction"}:
            a.confidence = None
            p = {"scores": 0.8, "tie": 0.5, "contradiction": 0.4}[case]
            a.probabilities = {first: p, other: 1 - p, none: 0}
        elif case == "none":
            a.choice = none
        elif case == "bad-name":
            a.name = "other"
        elif case == "bad-kind":
            a.kind = "predicate"
        elif case == "unknown":
            a.choice = "unknown"
        elif case == "missing":
            a.probabilities = {other: 1}
        elif case == "empty":
            a.probabilities = {}
        else:
            a.confidence = {
                "bool": True,
                "nan": math.nan,
                "large": 2,
                "negative": -1,
                "string": "1",
                "weak": 0.49,
                "unscored": None,
            }.get(case, a.confidence)
        return [a] * (2 if case == "twice" else 1)

    async def run():
        resolver = Resolver(AsyncMock(return_value=FIXTURE[1:3]), None, FrameRing(), Mock(decide=decide))
        found = await resolver.find("destination", wait_s=0)
        assert bool(found) == (case in ("good", "scores"))
        if found:
            assert found.via == "ax+choice" and found.role == "AXTextField"

    asyncio.run(run())


def test_live_choices_exclude_input_values_and_expire_if_the_screen_changes():
    async def run():
        s, _ = local_session()
        chooser = AsyncMock()
        grounder = AsyncMock()
        query = AsyncMock(return_value=[dict(FIXTURE[1], value="synthetic draft")])

        async def decide(questions):
            options = questions[0].options
            assert "Search" in options[0] and "synthetic draft" not in str(options)
            s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now(), changed=True))
            return [Answer("target", "choice", choice=options[0], confidence=1)]

        chooser.decide.side_effect = decide
        resolver = Resolver(query, grounder, s.ring, chooser=chooser)
        assert not await resolver.find("destination", wait_s=0)
        chooser.decide.assert_awaited_once()
        grounder.locate.assert_not_awaited()
        await s.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "target,rows",
    [
        ("搜索按钮", [dict(FIXTURE[2], title="删除")]),
        ("Search field", [FIXTURE[2]]),
        ("Search", [dict(FIXTURE[2], enabled=False)]),
        ("Search", [dict(FIXTURE[2], inexact=True)]),
        ("Search", FIXTURE[1:3]),
        ("Search button", [FIXTURE[2], dict(FIXTURE[2], y=450)]),
        ("Save", [dict(FIXTURE[2], title="Save As")]),
        ("Invoice 11", [dict(FIXTURE[2], title="Invoice 110")]),
        ("first result", [dict(FIXTURE[3], title="Search results")]),
        ("second result", FIXTURE[4:5]),
        ("second result", [FIXTURE[4], dict(FIXTURE[5], enabled=False), FIXTURE[6]]),
        ("第十一个结果", [dict(FIXTURE[2], title="一個結果") for _ in range(11)]),
        ("第十一", [dict(FIXTURE[2], title="一") for _ in range(11)]),
    ],
)
def test_live_models_cannot_override_an_explicit_mismatch_or_ambiguous_name(target, rows):
    async def run():
        s, _ = local_session()
        grounder, chooser = AsyncMock(name="vision"), AsyncMock()
        grounder.locate.return_value = (1200, 568)

        async def choose(questions):
            return [Answer("target", "choice", choice=questions[0].options[0], confidence=1)]

        chooser.decide.side_effect = choose
        r = Resolver(AsyncMock(return_value=rows), grounder, s.ring, chooser)
        assert not await r.find(target, wait_s=0)
        chooser.decide.assert_not_awaited()
        grounder.locate.assert_not_awaited()
        await s.close()

    asyncio.run(run())


def test_live_can_still_use_vision_without_mac_controls():
    async def run():
        s, _ = local_session()
        grounder = AsyncMock()
        grounder.name = "vision"
        grounder.locate.return_value = (1200, 568)
        r = Resolver(AsyncMock(return_value=[]), grounder, s.ring)
        assert (await r.find("Search button", wait_s=0)).via == "grounder:vision"
        await s.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "bad",
    [
        {"enabled": "false"},
        {"inexact": 1},
        {"w": 0},
        {"h": -1},
        {"x": -1},
        {"y": True},
        {"x": 1280},
        {"y": 820},
        {"role": "AXSecureTextField"},
        {"frame": [640, 480]},
    ],
)
def test_bad_mac_row_cannot_shift_an_ordinal_or_hand_off_to_vision(bad):
    async def run():
        s, _ = local_session()
        rows = [dict(FIXTURE[4], **bad), FIXTURE[5], FIXTURE[6]]
        s.request = AsyncMock(return_value=dict(elements=rows, frame=bad.get("frame", [1280, 831])))
        model = AsyncMock()
        r = Resolver(lambda: Session.ax_query(s), model, s.ring, model)
        assert await r.find("second result", wait_s=0) is None
        model.locate.assert_not_awaited()
        model.decide.assert_not_awaited()
        await s.close()

    asyncio.run(run())


def test_live_query_keeps_all_rows_but_no_values_and_never_waits_for_unrequested_enablement():
    async def run():
        s, _ = local_session()
        controls = [dict(FIXTURE[2], value="draft", title=str(i), enabled=i != 2) for i in range(300)]
        s.request = AsyncMock(return_value=dict(elements=controls))
        rows = await Session.ax_query(s)
        assert len(rows) == 300 and all("value" not in c for c in rows)
        query = AsyncMock(side_effect=[rows, [dict(rows[2], enabled=True)]])
        r = Resolver(query, AsyncMock(), s.ring)
        assert not await r.find("2 button")
        query.assert_awaited_once()
        await s.close()

    asyncio.run(run())


def test_voiced_and_resample():
    assert voiced(tone(0.04)) and not voiced(silence(0.04))
    out = resample_pcm16(tone(0.1), 24000, 16000)
    assert abs(len(out) // 2 - 1600) <= 1


def test_usage_cost():
    u = usage_from(
        {
            "promptTokensDetails": [
                {"modality": "AUDIO", "tokenCount": 1000},
                {"modality": "IMAGE", "tokenCount": 2000},
                {"modality": "TEXT", "tokenCount": 500},
            ],
            "responseTokenCount": 30,
            "thoughtsTokenCount": 20,
        }
    )
    assert (u.in_audio, u.in_image, u.in_text, u.out_text) == (1000, 2000, 500, 50)
    assert abs(u.cost("gemini-4-live") - (1000 * 3 + 2000 * 1 + 500 * 0.75 + 50 * 4.5) / 1e6) < 1e-12
    o = oa_usage(
        {"input_token_details": {"audio_tokens": 10, "image_tokens": 5}, "output_token_details": {"text_tokens": 3}}
    )
    assert (o.in_audio, o.in_image, o.out_text) == (10, 5, 3)
    assert Usage().cost("unknown-model") == 0.0


class StubGeminiSession:
    def __init__(self, msgs):
        self.msgs = list(msgs)

    async def recv_message(self):
        if not self.msgs:
            from letitcook.providers.base import ProviderError

            raise ProviderError("closed")
        return self.msgs.pop(0)


def test_gemini_events_parsing():
    b = GeminiLiveBackend(api_key="k")
    b.session = StubGeminiSession(
        [
            {"voiceActivity": {"type": "ACTIVITY_START"}},
            {"serverContent": {"inputTranscription": {"text": "search for Jev"}}},
            {"toolCall": {"functionCalls": [{"id": "c1", "name": "act", "args": {"lines": ["press enter"]}}]}},
            {"serverContent": {"interrupted": True}},
            {
                "serverContent": {"outputTranscription": {"text": "Done."}, "turnComplete": True},
                "usageMetadata": {"promptTokenCount": 10, "responseTokenCount": 2},
            },
        ]
    )

    async def run():
        return [e async for e in b.events()]

    kinds = [(e.kind, e.name or e.text) for e in asyncio.run(run())]
    assert ("activity", "") in kinds
    assert ("transcript_in", "search for Jev") in kinds
    assert ("tool_call", "act") in kinds
    assert ("interrupted", "") in kinds
    assert ("transcript_out", "Done.") in kinds and ("turn_complete", "") in kinds
    assert kinds[-1][0] == "closed"


@pytest.mark.parametrize("backend", [GeminiLiveBackend, OpenAIRealtimeBackend])
def test_live_uses_system_socks_proxy(backend, monkeypatch):
    from python_socks.async_.asyncio import Proxy

    # macOS reports a system SOCKS proxy with an http:// prefix.
    monkeypatch.setattr("urllib.request.getproxies", lambda: {"socks": "http://127.0.0.1:1080"})
    monkeypatch.setattr("urllib.request.proxy_bypass", lambda host: False)
    dial = AsyncMock(side_effect=OSError("mock SOCKS dial"))
    monkeypatch.setattr(Proxy, "connect", dial)

    async def run():
        # Stay offline even if a backend stops using the system proxy.
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "create_connection", AsyncMock(side_effect=AssertionError("unexpected network")))
        with pytest.raises(OSError, match="mock SOCKS dial"):
            await backend(api_key="k", base_url="https://live.invalid").connect("sys", [])

    asyncio.run(run())
    dial.assert_awaited_once()
    assert dial.await_args.args == ("live.invalid", 443)


@pytest.mark.parametrize("site", ["gemini-live", "openai-live", "openai-realtime-planner"])
@pytest.mark.parametrize(
    "base_url", ["https://127.0.0.1:9/v1", "https://localhost:9/v1", "https://[::1]:9/v1", "http://127.0.0.1:9/v1"]
)
def test_loopback_base_url_never_goes_through_the_proxy(site, base_url, monkeypatch):
    # With SOCKS_PROXY set and no NO_PROXY, a local server's key and frames
    # must not be handed to the proxy (the httpx clients and dexter skip it too).
    from python_socks.async_.asyncio import Proxy

    from letitcook.providers.openai_realtime import OpenAIRealtime

    monkeypatch.setattr("urllib.request.getproxies", lambda: {"socks": "http://127.0.0.1:1080"})
    monkeypatch.setattr("urllib.request.proxy_bypass", lambda host: False)
    proxied = AsyncMock(side_effect=AssertionError("dialed the proxy"))
    monkeypatch.setattr(Proxy, "connect", proxied)

    async def run():
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "create_connection", AsyncMock(side_effect=OSError("direct dial")))
        with pytest.raises(OSError, match="direct dial"):
            if site == "gemini-live":
                await GeminiLiveBackend(api_key="k", base_url=base_url).connect("sys", [])
            elif site == "openai-live":
                await OpenAIRealtimeBackend(api_key="k", base_url=base_url).connect("sys", [])
            else:
                async for _ in OpenAIRealtime(api_key="k", base_url=base_url).stream([]):
                    pass

    asyncio.run(run())
    proxied.assert_not_awaited()


@pytest.mark.parametrize("gemini", [False, True])
@pytest.mark.parametrize("phase", ["dial", "setup", "fail", "queued", "reply", "frame", "event"])
def test_realtime_stop_discards_pending_sends(monkeypatch, gemini, phase):
    from letitcook.providers.base import ProviderError
    from letitcook.providers.gemini_live import GeminiLiveProvider

    ready, resume = asyncio.Event(), asyncio.Event()
    client = GeminiLiveProvider(api_key="k").open_session() if gemini else OpenAIRealtimeBackend(api_key="k")
    first, second = AsyncMock(), AsyncMock()
    old, new = first.__aenter__.return_value, second.__aenter__.return_value
    new.recv.return_value = '{"setupComplete":{}}'
    monkeypatch.setattr("letitcook.providers._ws.client.connect", Mock(side_effect=[first, second]))

    async def pause():
        ready.set()
        await resume.wait()

    async def enter(*_):
        if phase == "dial":
            await pause()
        return old

    async def send(raw):
        if phase == "fail":
            raise OSError("connection lost")
        if old.send.await_count == 1:
            if phase == "setup" and not gemini:
                await pause()
        elif phase in {"reply", "frame"}:
            await pause()

    async def packet():
        if gemini and phase != "setup" and old.recv.await_count == 1:
            return '{"setupComplete":{}}'
        await pause()
        if gemini:
            return '{"setupComplete":{},"sessionResumptionUpdate":{"newHandle":"old","resumable":true}}'
        return '{"type":"response.output_text.delta","delta":"prior reply"}'

    first.__aenter__.side_effect = enter
    old.send.side_effect = send
    old.recv.side_effect = packet

    def start():
        return client.connect() if gemini else client.connect("sys", [])

    async def run():
        if phase == "fail":
            with pytest.raises(OSError):
                await start()
            assert client._ws is None
            first.__aexit__.assert_awaited_once()
        else:
            lock = client._send_lock if gemini else client._lock
            if phase in {"dial", "setup"}:
                pending = start()
            else:
                await start()
                if phase == "queued":
                    await lock.acquire()
                if phase == "event":
                    pending = client.recv_message() if gemini else anext(client.events(), None)
                elif phase == "frame":
                    pending = client.send_frame(Frame(b"old", 3, 4, 0))
                else:
                    pending = client.send_text("hello")
            prior = asyncio.create_task(pending)
            if phase == "queued":
                await asyncio.sleep(0)
                assert not prior.done()
            else:
                await ready.wait()
            await client.close()
            await start()
            resume.set()
            if phase == "queued":
                lock.release()
            if phase == "event" and not gemini:
                assert await prior is None
            else:
                with pytest.raises(ProviderError, match="closed|not connected"):
                    await prior
            if gemini:
                assert client.state.resumption_handle is None and client.state.frames_sent == 0
            else:
                assert not client._images
            new.send.assert_awaited_once()
            await client.send_text("new request")
            assert new.send.await_count == (2 if gemini else 3)
            await client.close()
            second.__aexit__.assert_awaited_once()
        await client.close()
        first.__aexit__.assert_awaited_once()
        assert old.send.await_count == {"dial": 0, "reply": 2, "frame": 2}.get(phase, 1)

    asyncio.run(asyncio.wait_for(run(), 2))


def test_openai_session_update_has_tools_and_vad():
    b = OpenAIRealtimeBackend(api_key="k")
    from letitcook.live import TOOLS

    s = b.session_update("sys", TOOLS)["session"]
    assert {t["name"] for t in s["tools"]} == {"act", "find", "check", "say", "task", "draw"}
    assert s["audio"]["input"]["turn_detection"]["interrupt_response"] is True
    assert b.prefers_crops and b.max_fps <= 1


@pytest.mark.parametrize("backend,rate", [(OpenAIRealtimeBackend, 24000), (QwenOmniBackend, 16000)])
def test_live_realtime_wire_format_preserves_model_and_audio(monkeypatch, backend, rate):
    from urllib.parse import parse_qs, urlsplit

    from letitcook.live import TOOLS

    ws = AsyncMock()
    connect = Mock(return_value=AsyncMock())
    connect.return_value.__aenter__.return_value = ws
    monkeypatch.setattr("letitcook.live.openai.connect", connect)
    model = "voice 2&x=3+中文"
    b = backend(model=model, api_key="fixture", base_url="https://example.invalid/v1/")
    packets = [(tone(0.08, rate=source), source) for source in (16000, 24000, 48000)]

    async def run():
        await b.connect("sys", TOOLS)
        for pcm, source in packets:
            await b.send_audio(pcm, source)
        await b.send_frame(Frame(b"fixture", 3, 4, 0))
        await b.close()

    asyncio.run(run())
    url = urlsplit(connect.call_args.args[0])
    assert url.scheme == "wss" and url.path == "/v1/realtime" and parse_qs(url.query) == {"model": [model]}
    setup, *audio, picture = [json.loads(c.args[0]) for c in ws.send.await_args_list]
    assert setup["session"]["tools"] == [dict(type="function", **vars(tool)) for tool in TOOLS]
    for data, (pcm, source) in zip(audio, packets, strict=True):
        assert data["type"] == "input_audio_buffer.append"
        assert base64.b64decode(data["audio"]) == resample_pcm16(pcm, source, rate)
    if backend is QwenOmniBackend:
        assert picture == {"type": "input_image_buffer.append", "image": "Zml4dHVyZQ=="}
    else:
        assert picture["item"]["content"][0]["image_url"] == "data:image/jpeg;base64,Zml4dHVyZQ=="


def test_openai_dispatches_only_completed_function_calls():
    def call(call_id, status):
        fields = dict(call_id=call_id, name="say", arguments='{"text":"hello"}')
        yield dict(type="response.function_call_arguments.done", **fields)
        yield dict(type="response.output_item.done", item=dict(type="function_call", status=status, **fields))

    messages = [
        *call("c1", "completed"),
        *call("c2", "incomplete"),
        dict(type="response.done", response=dict(status="cancelled")),
        *call("c3", "completed"),
        dict(type="response.done", response=dict(status="completed")),
    ]

    async def run():
        b = OpenAIRealtimeBackend(api_key="k")
        b._ws = Mock(recv=AsyncMock(side_effect=map(json.dumps, messages)))
        events = b.events()
        assert await anext(events) == LiveEvent("tool_call", call_id="c1", name="say", args={"text": "hello"})
        assert await anext(events) == LiveEvent("interrupted")
        assert await anext(events) == LiveEvent("turn_complete")
        assert await anext(events) == LiveEvent("tool_call", call_id="c3", name="say", args={"text": "hello"})
        assert await anext(events) == LiveEvent("turn_complete")

    asyncio.run(run())


def test_qwen_dispatches_on_arguments_done():
    b = QwenOmniBackend(api_key="k")
    call = dict(type="response.function_call_arguments.done", call_id="c1", name="say", arguments='{"text":"hi"}')
    b._ws = Mock(recv=AsyncMock(side_effect=[json.dumps(call)]))
    assert asyncio.run(anext(b.events())) == LiveEvent("tool_call", call_id="c1", name="say", args={"text": "hi"})


def test_live_heartbeat_skips_decode_but_a_new_layout_always_sends_the_whole_frame(monkeypatch):
    agent = LiveAgent(None, FakeLiveBackend(), None, None)
    agent.backend.prefers_crops = True
    base = Frame(jpeg(320, 160), 320, 160, 1, meta={"region": [10, 10, 320, 160]})
    _, _, thumb = agent._frame_update(base, None)
    assert thumb.mode == "RGB" and max(thumb.size) <= 400
    current = Frame(base.jpeg, 320, 160, 2, meta=dict(base.meta))
    with monkeypatch.context() as patch:
        patch.setattr(Image, "open", lambda *_: pytest.fail("decoded an exact heartbeat"))
        assert agent._frame_update(current, (base, thumb)) is None
    for change in ({"display": 2}, {"region": [-5, 10, 320, 160]}, {"windows": 2}, {"scale": 2}):
        current.meta = base.meta | change
        sent, note, _ = agent._frame_update(current, (base, thumb))
        assert sent is current and not note


@pytest.mark.parametrize("crops", [False, True])
@pytest.mark.parametrize("mode", ["RGB", "L", "CMYK"])
def test_live_keeps_color_changes_and_crops_the_original_mac_pixels(crops, mode):
    from letitcook.capture.gate import encode_jpeg

    agent = LiveAgent(None, FakeLiveBackend(), None, None)
    agent.backend.prefers_crops = crops
    size = (1279, 831)
    icon = (1266, 819, *size)

    def screen(color):
        image = Image.new("RGB", size, "white")
        image.paste(color, icon)
        data = BytesIO()
        image.convert(mode).save(data, "JPEG", quality=80)
        return Frame(data.getvalue(), *size, 1, seq=3, meta={"region": [-500, 40, 640, 416], "scale": 2})

    prev = screen("#ff0000" if mode != "L" else "black")
    _, _, thumb = agent._frame_update(prev, None)
    current = screen("#008200")
    update = agent._frame_update(current, (prev, thumb))
    assert update is not None
    sent, note, _ = update
    if not crops:
        assert sent is current and not note
        return
    x, y, w, h = sent.meta["crop"]
    assert (x + w, y + h) == size and x <= icon[0] and y <= icon[1]
    assert w < 80 and h < 80 and "1279x831" in note and sent.seq == current.seq
    assert sent.meta["region"] == current.meta["region"] and "crop" not in current.meta
    with Image.open(BytesIO(current.jpeg)) as img:
        assert sent.jpeg == encode_jpeg(img.convert("RGB").crop((x, y, *size)), 75)


@pytest.mark.parametrize(
    "case",
    (
        "old delayed missing same window early valid split next change front back "
        "late equal undated real transcript gap stopped replaced lost"
    ).split(),
)
def test_live_check_needs_current_evidence_from_after_input(case):
    async def run():
        s, _ = local_session()
        s.emit, s.local = AsyncMock(), False
        s.state["frontmost_app"] = "Fixture"
        s.live = agent = LiveAgent(s, FakeLiveBackend(), None, Mock())

        def push(value, captured, revision=1):
            b = BytesIO()
            Image.new("RGB", (240, 160), value).save(b, "JPEG")
            frame = s.ring.push(Frame(b.getvalue(), 240, 160, s.clock.now(), meta={"client_ts": 30}))
            if captured:
                frame.meta.update(captured=captured, meta_received=True, window_revision=revision)
            return frame

        async def request(*args, **kw):
            if case == "lost":
                return None
            if case == "early":
                push("white", 21)
            if case == "replaced":
                s.live = LiveAgent(s, FakeLiveBackend(), None, Mock())
            return {"ok": True, "at": None if case == "missing" else 20}

        async def decide(questions, *, images):
            if case == "next":
                await agent.tool_act(["press tab"])
            if case == "change":
                push("red", 22)
            if case == "front":
                s.state["frontmost_app"] = "Other"
            if case == "gap":
                s.note_frames_held("paused")
                s.note_frames_held(None)
                push("white", 23)
            if case == "stopped":
                s.stopping = True
            if case == "back":
                push("red", 22, 2)
                push("white", 23)
            if case == "valid":
                push("white", 23)
            return [Answer("check", "predicate", probability=0.9)]

        s.request = request
        agent.decider.decide = AsyncMock(side_effect=decide)
        push("black", 18)
        try:
            assert (await agent.tool_act(["press return"]))["ok"] is (case != "lost")
            if case == "replaced":
                assert s.live.last_action is None
                return
            if case == "transcript":
                await agent._on_event(LiveEvent("transcript_in", text="press return", final=True))
            if case in ("late", "equal", "undated", "real"):
                push("red" if case == "real" else "white", {"equal": 20, "undated": None}.get(case, 19))
            if case == "split":
                f = push("white", None)
                work = asyncio.create_task(agent.tool_check("Saved?"))
                await asyncio.sleep(0)
                agent.decider.decide.assert_not_called()
                f.meta.update(captured=21, meta_received=True, window_revision=1)
                s.ring.notify()
                result = await work
            else:
                if case not in ("old", "early", "transcript"):
                    push(
                        "black" if case == "same" else "white",
                        19 if case == "delayed" else 21,
                        2 if case == "window" else 1,
                    )
                result = await agent.tool_check("Saved?")
            assert result["ok"] == (case in ("early", "valid", "split", "real"))
            if case in (
                "old",
                "delayed",
                "missing",
                "lost",
                "same",
                "window",
                "late",
                "equal",
                "undated",
                "transcript",
            ):
                agent.decider.decide.assert_not_called()
        finally:
            s.stopping = False
            s.live = None
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 2))


@pytest.mark.parametrize(
    "replies",
    [
        [Answer("check", "predicate", probability=p)]
        for p in (True, 0.5, -1, 2, math.inf, math.nan, "0.8", None, 0.1, 0.9)
    ]
    + [
        [],
        [Answer("check", "predicate", probability=0.9)] * 2,
        [Answer("other", "predicate", 1)],
        [Answer("check", "choice", 1)],
    ],
)
def test_live_check_does_not_turn_an_uncertain_or_malformed_verdict_into_a_fact(replies):
    async def run():
        s, _ = local_session()
        agent = LiveAgent(s, FakeLiveBackend(), None, Mock())
        try:
            agent.decider.decide = AsyncMock(return_value=replies)
            result = await agent.tool_check()
            if len(replies) == 1 and replies[0].probability in (0.1, 0.9):
                assert result["ok"] and result["answer"] == ("yes" if replies[0].probability == 0.9 else "no")
            else:
                assert not result["ok"] and "answer" not in result
        finally:
            await s.close()

    asyncio.run(run())


def test_live_retries_a_declined_crop_against_the_last_accepted_screen():
    async def run():
        s = Session(Config())
        backend = FakeLiveBackend()
        backend.prefers_crops = True
        agent = LiveAgent(s, backend, None, None)
        agent.frame_gap = lambda: 0
        screen = Image.new("RGB", (320, 160))
        screen.paste("white", (32, 32, 62, 62))
        buf = BytesIO()
        screen.save(buf, "JPEG")
        sends = []

        async def send(frame, note):
            sends.append((frame.jpeg, frame.meta.get("crop"), note))
            if len(sends) == 3:
                raise StopAsyncIteration
            s.ring.push(Frame(buf.getvalue(), 320, 160, s.clock.now()))
            return len(sends) == 1

        backend.send_frame = send
        s.ring.push(Frame(jpeg(320, 160), 320, 160, s.clock.now()))
        try:
            async with asyncio.timeout(1):
                with pytest.raises(StopAsyncIteration):
                    await agent._frames()
            assert sends[1] == sends[2] and sends[1][1]
            assert agent.metrics.frames_sent == 1 and agent.metrics.crops_sent == 0
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("arrival", ["metadata", "hold", "newer", "late old", "split"])
def test_live_waits_only_for_the_current_mac_crop(arrival):
    async def run():
        s = Session(Config())
        backend = FakeLiveBackend()
        agent = LiveAgent(s, backend, None, None)
        sent = []

        async def send(f, note):
            sent.append((f.seq, f.meta.get("region")))
            raise StopAsyncIteration

        backend.send_frame = send
        frame = s.ring.push(Frame(jpeg(160, 80), 160, 80, 1, meta={"client_ts": 1}))
        task = asyncio.create_task(agent._frames())
        try:
            await asyncio.sleep(0)
            assert not sent and s.ring._waiters
            view = [-80, 0, 160, 80]
            if arrival == "hold":
                s.ring.set_held(True)
                s.ring.set_held(False)
                s.ring.push(Frame(frame.jpeg, 160, 80, 2))
            else:
                latest = frame
                if arrival != "metadata":
                    latest = s.ring.push(Frame(frame.jpeg, 160, 80, 2, meta={"client_ts": 2}))
                if arrival in ("late old", "split"):
                    await s.receive(json.dumps(dict(type="media.frame.meta", data=dict(seq=1, region=[0, 0, 160, 80]))))
                    await asyncio.sleep(0.08 if arrival == "split" else 0)
                    assert not sent
                latest.meta.update(region=view, meta_received=True)
                s.ring.notify()
            # Dispatch the ready screen without waiting out a superseded frame's grace period.
            for _ in range(5):
                await asyncio.sleep(0)
            assert sent == [(s.ring.seq, None if arrival == "hold" else view)]
            with pytest.raises(StopAsyncIteration):
                await task
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await s.close()

    asyncio.run(run())


def test_live_resume_does_not_substitute_send_time_for_a_missing_capture_clock():
    async def run():
        s = Session(Config())
        agent = LiveAgent(s, FakeLiveBackend(), None, None)
        try:
            s.ring.push(Frame(b"old", 1, 1, 1, meta={"client_ts": 10, "captured": 9}))
            agent.client_after, agent.share_after = 10, 1
            frame = s.ring.push(Frame(b"new", 1, 1, 2, meta={"client_ts": 11, "meta_received": True}))
            assert not agent._ready(frame)
            frame.meta["captured"] = 10.5
            assert agent._ready(frame)
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("limit", "resume", "expected"), [(1, None, "FFFFF"), (2, None, "FCFFC"), (3, None, "FCCFC"), (3, 3, "FCFFC")]
)
def test_openai_crops_keep_a_full_screen_in_context(limit, resume, expected):
    from letitcook.live.agent import LiveAgent

    # F = full screen, C = crop. Two small changes, a new screen, then a small change.
    screen = Image.new("RGB", (320, 160))
    frames = []
    boxes = [None, (16, 16, 48, 48), (256, 96, 288, 128), (0, 0, 320, 160), (80, 64, 112, 96)]
    for seq, box in enumerate(boxes, 1):
        if box:
            screen.paste("black" if seq == 5 else "white", box)
        buf = BytesIO()
        screen.save(buf, "JPEG")
        frames.append(Frame(buf.getvalue(), *screen.size, t=float(seq), seq=seq))

    async def run():
        session = Session(Config())
        source = iter(frames)
        wait = session.ring.wait_for

        async def feed(predicate, timeout, **options):
            frame = next(source, None)
            if frame is None:
                raise StopAsyncIteration
            if frame.seq == resume:
                session.note_frames_held("paused")
                session.ring.push(Frame(jpeg(320, 160), 320, 160, frame.t))
                session.note_frames_held(None)
                assert not predicate(session.ring.newest())
            session.ring.push(frame, seq=1 if frame.seq == resume else None)
            return await wait(predicate, timeout, **options)

        session.ring.wait_for = feed
        backend = OpenAIRealtimeBackend(api_key="k")
        backend.keep_images = limit
        backend._ws = AsyncMock()
        agent = LiveAgent(session, backend, None, None)
        agent.frame_gap = lambda: 0
        with pytest.raises(StopAsyncIteration):
            await agent._frames()
        return [json.loads(call.args[0]) for call in backend._ws.send.await_args_list]

    # Replay the wire messages. Even between deletes a crop needs its full screen.
    retained = {}
    sent = ""
    for message in asyncio.run(run()):
        if message["type"] == "conversation.item.delete":
            del retained[message["item_id"]]
        else:
            assert len(retained) <= limit
            item = message["item"]
            content = item["content"]
            kind = "C" if content[0]["type"] == "input_text" else "F"
            if kind == "F":
                assert content[-1]["image_url"] == frames[len(sent)].data_url()
            retained[item["id"]] = kind
            sent += kind
        assert next(iter(retained.values())) == "F"
    assert sent == expected
    assert len(retained) <= limit


def test_openai_crops_cannot_outlive_their_screen(monkeypatch):
    cm = AsyncMock()
    first, second = AsyncMock(), AsyncMock()
    cm.__aenter__.side_effect = [first, second]
    monkeypatch.setattr("letitcook.live.openai.connect", Mock(return_value=cm))

    async def run():
        backend = OpenAIRealtimeBackend(api_key="k")
        full = Frame(jpeg(320, 160), 320, 160, 0)
        crop = Frame(jpeg(16, 16), 16, 16, 1, meta={"crop": [8, 8, 16, 16]})
        await backend.connect("sys", [])
        assert await backend.send_frame(full)
        assert await backend.send_frame(crop, "update")
        assert not await backend.send_frame(crop, "update")
        await backend.close()
        await backend.connect("sys", [])
        assert not await backend.send_frame(crop, "update")
        assert await backend.send_frame(full)
        await backend.close()

    asyncio.run(run())
    # No deletes referencing image IDs from the old connection.
    assert [json.loads(c.args[0])["type"] for c in second.send.await_args_list] == [
        "session.update",
        "conversation.item.create",
    ]


def local_session():
    cfg = Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture")
    s = Session(cfg)
    s.capabilities = {"ax.query"}
    s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now()))
    seen = []

    async def ax_query():
        seen.append(1)
        return FIXTURE

    s.ax_query = ax_query
    return s, seen


async def live_click(row, *, line=None, extra=(), approve=False, change="", confirmations=True):
    """A private Mac sends AX replies but no numbered table. Record only posted input."""
    s, _ = local_session()
    s.local, s.target_app, s.capture_mode = False, "Fixture", "app"
    s.modes, s.mode = {"dry-run", "background"}, "background"
    s.confirmations = confirmations
    prompts, sent = [], []
    rows = [dict(FIXTURE[2], **row), *extra]
    query = AsyncMock(return_value=rows)
    resolver = Resolver(query, None, s.ring, LocalDecider())
    s.live = a = LiveAgent(s, FakeLiveBackend(), resolver, LocalDecider())

    async def emit(kind, **data):
        if kind == "confirm.request":
            prompts.append(data["summary"])
            if change == "button":
                rows[0]["title"] = "Pay"
            if change == "help":
                rows[0]["help"] = "Send"
            if change == "disabled":
                rows[0]["enabled"] = False
            if change == "overlap":
                rows.append(dict(FIXTURE[2], title="Send"))
            if change == "lost":
                query.return_value = None
            if change == "exception":
                query.side_effect = TimeoutError()
            if change == "window":
                s.ring.newest().meta["window_revision"] = 2
            if change == "app":
                s.target_app = "Other"
            s.resolve(data["confirm_id"], approve)
        if kind == "computer.label.updated" and data["label"] == "Working" and change in ("pixels", "heartbeat"):
            s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now(), changed=change == "pixels"))
        if kind == "computer.commands":
            cmd = data["cmds"][0]
            sent.append(cmd["line"])
            s.resolve(cmd["cmd_id"], {"ok": True, "at": 1, "observed": {"via": "pid-events"}})

    s.emit = emit
    try:
        label = row.get("title", "Search")
        assert (await a.tool_find(label))["found"]
        assert "private draft" not in str(a.refs["t1"].nearby)
        result = await a.tool_act([line or "click @t1"])
        return result, prompts, sent, query.await_count
    finally:
        await s.close()


@pytest.mark.parametrize(
    "row,line,extra",
    [
        (dict(title="Delete"), "click @t1", []),
        (dict(title="Delete"), "click @t1 [left][x2]", []),
        (dict(title="删除"), 'click @"删除按钮"', []),
        (dict(title="Send"), "double @t1", []),
        (dict(title="Pay"), "click 1200 567", []),
        (dict(title="🗑", help="Move to Trash"), "click @t1", []),
        (dict(title="↗", id="send-button"), "click @t1", []),
        (dict(title="OK", dialog="Delete this file?"), "click @t1", []),
        (dict(title="Next"), "click @t1", [dict(FIXTURE[2], title="Delete")]),
        (dict(title="Send"), 'drag @"Search field" @t1', [FIXTURE[1]]),
        (dict(title="Send"), 'drag @t1 @"Search field"', [FIXTURE[1]]),
    ],
)
def test_live_location_preserves_the_local_risk_floor(row, line, extra, monkeypatch):
    risk = AsyncMock()
    monkeypatch.setattr("letitcook.safety.gate.SafetyGate.risk", risk)
    row["value"] = "private draft"
    out, prompts, sent, _ = asyncio.run(live_click(row, line=line, extra=extra))
    assert len(prompts) == 1 and "private draft" not in prompts[0]
    assert not out["ok"] and not sent
    risk.assert_not_called()


@pytest.mark.parametrize(
    "change", ["button", "help", "disabled", "overlap", "lost", "exception", "window", "app", "pixels"]
)
def test_live_approval_does_not_transfer_to_a_different_target(change):
    out, prompts, sent, _ = asyncio.run(live_click(dict(title="Delete"), approve=True, change=change))
    assert len(prompts) == 1 and not sent and not out["ok"]
    assert "stale_target" in out["error"]


def test_live_bracketed_clicks_keep_the_target_and_confirmation_checks():
    out, prompts, sent, calls = asyncio.run(live_click(dict(title="Delete"), line="click @t1 [left]", approve=True))
    assert out["ok"] and len(prompts) == 1 and calls == 2 and sent == ["click 1200 568 left"]
    out, prompts, sent, calls = asyncio.run(live_click(dict(title="Search"), line="click @t1 [right][x2]"))
    assert out["ok"] and not prompts and calls == 1 and sent == ["click 1200 568 right x2"]
    for line in ("click 1 1 [right]", "click @t1 [left][right]", "click @t1 [x2] press return"):
        out, prompts, sent, _ = asyncio.run(live_click(dict(title="Search"), line=line))
        assert not out["ok"] and not prompts and not sent


def test_live_click_rechecks_approved_controls_without_an_extra_query_for_ordinary_actions():
    for row in (dict(title="Cancel", dialog="Delete this file?"), dict(title="Search")):
        out, prompts, sent, calls = asyncio.run(live_click(row, change="heartbeat"))
        assert out["ok"] and not prompts and sent == ["click 1200 568"] and calls == 1
    out, prompts, sent, calls = asyncio.run(live_click(dict(title="Delete"), approve=True))
    assert out["ok"] and len(prompts) == 1 and sent == ["click 1200 568"] and calls == 2
    out, prompts, sent, calls = asyncio.run(live_click(dict(title="Delete"), confirmations=False))
    assert out["ok"] and not prompts and sent == ["click 1200 568"] and calls == 1
    for args in (dict(line="click 1200 579"), dict(change="pixels")):
        out, prompts, sent, _ = asyncio.run(live_click(dict(title="Search"), **args))
        assert not out["ok"] and not prompts and not sent


@pytest.mark.parametrize("in_flight", [False, True])
def test_live_wakes_on_a_matching_table_but_uses_fresh_coordinates(monkeypatch, in_flight):
    # Make polling too late to pass, without relying on sub-250 ms scheduling.
    monkeypatch.setattr("letitcook.live.resolve.AX_POLL_S", 30)

    async def run():
        s, _ = local_session()
        s.local, s.target_app = False, "FixtureApp"
        asked, release = asyncio.Event(), asyncio.Event()
        results = [dict(e, n=i) for i, e in enumerate(FIXTURE[4:], 1)]

        async def query():
            if not asked.is_set():
                asked.set()
                await release.wait()
                return []
            # The button moved between the push and the next AX read.
            return [results[0], dict(results[1], x=400)]

        s.ax_query = AsyncMock(side_effect=query)
        await s.live_start()
        try:
            if not in_flight:
                release.set()
            lookup = asyncio.create_task(s.live.resolver.find("second result", wait_s=30))
            await asyncio.wait_for(asked.wait(), 2)
            data = dict(table="t1", frame_seq=1, frame=[1280, 831], elements=results)
            await s.receive(json.dumps(dict(type="ax.elements", data=data)))
            release.set()
            found = await asyncio.wait_for(lookup, 2)
            assert (found.x, found.y) == (445, 640)
            assert s.ax_query.await_count == 2
        finally:
            await s.close()

    asyncio.run(run())


def test_live_start_keeps_a_command_started_during_connect(monkeypatch):
    async def run():
        s, _ = local_session()
        s.local = False
        pending = asyncio.Event()

        async def emit(kind, **data):
            if kind == "computer.commands":
                pending.set()

        s.emit = emit
        monkeypatch.setattr(FakeLiveBackend, "connect", lambda *_: asyncio.wait_for(pending.wait(), 2))
        action = asyncio.create_task(s.call("act", lines=["hold shift"]))
        try:
            await s.live_start()
            assert s.live is not None and s.status == "Working"
            assert s.held == {"shift"}
            s.resolve(s.cmd_id, {"ok": True})
            assert "(ok" in (await asyncio.wait_for(action, 2))[-1]
            assert s.status == "Listening" and not s.held
        finally:
            await s.close()
            await asyncio.gather(action, return_exceptions=True)

    asyncio.run(run())


@pytest.mark.parametrize(
    "failure", ["backlog", "packets", "invalid", "short", "empty", "gap", "repeat", "audio", "frames", "events", "eof"]
)
def test_lost_live_media_stops_all_streams_and_allows_restart(failure):
    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        await s.live_start()
        agent = s.live
        broken = OSError("private provider detail")

        async def messages():
            yield LiveEvent("activity", active=True)
            if failure == "events":
                raise broken

        async def feed(pcm, seq=1):
            await s.receive(HEADER.pack(4, 0, seq) + pcm)

        try:
            if failure == "backlog":
                await feed(silence(2))
                assert s.live is agent
                await feed(silence(0.04), 2)
            elif failure == "packets":
                agent.audio_q = asyncio.Queue(maxsize=1)
                await feed(b"ab")
                await feed(b"cd", 2)
            elif failure == "invalid":
                await feed(b"a")
            elif failure == "short":
                await s.receive(b"\x04")
            elif failure == "empty":
                await feed(b"")
            elif failure in ("gap", "repeat"):
                await feed(b"ab", 0xFFFFFFFF)
                await feed(b"cd", 0)
                assert s.live is agent
                await feed(b"ef", 2 if failure == "gap" else 0)
            elif failure == "audio":
                agent.backend.send_audio = AsyncMock(side_effect=broken)
                await feed(tone(0.04))
            elif failure == "frames":
                agent.backend.send_frame = AsyncMock(side_effect=broken)
            else:
                agent.backend.events = messages
            await asyncio.wait(agent.loops, timeout=0.5)
            assert s.live is None and not s.audio and agent.closed
            assert all(t.done() and (t.cancelled() or not t.exception()) for t in agent.loops)
            states = [c.kwargs for c in s.emit.await_args_list if c.args[0] == "live.state"]
            assert [e["on"] for e in states] == [True, False] and states[-1]["error"]
            assert "private provider detail" not in str(states)
            await s.live_start()
            assert s.live is not None and s.live is not agent
            await feed(b"ok", 99)
            assert s.live is not None
        finally:
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 3))


def test_provider_disconnect_releases_live_session_for_restart():
    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        await s.live_start()
        old = s.live
        old.backend.close = AsyncMock(wraps=old.backend.close)
        try:
            await old.backend.q.put(LiveEvent("closed"))
            await asyncio.wait_for(old.loops[0], 2)
            assert s.live is None
            assert all(task.done() for task in old.loops)
            old.backend.close.assert_awaited_once()
            await s.live_stop()  # A late client stop must not notify twice.
            await s.live_start()
            assert s.live is not None and s.live is not old
            states = [c.kwargs for c in s.emit.await_args_list if c.args[0] == "live.state"]
            assert [state["on"] for state in states] == [True, False, True]
            assert states[1]["error"] == "live session closed"
        finally:
            await s.live_stop()

    asyncio.run(run())


@pytest.mark.parametrize("text", ["draft notes", "scroll down"])
@pytest.mark.parametrize("disconnect", [False, True])
def test_live_close_finishes_cancelled_delegate(monkeypatch, text, disconnect):
    from letitcook.providers.fake import FakeProvider

    monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: FakeProvider(script="wait 100\n"))

    async def run():
        s, _ = local_session()
        sent = asyncio.Event()
        states = []

        async def emit(kind, **data):
            if kind == "computer.commands":
                sent.set()  # Leave the command waiting for its acknowledgement.
            elif kind == "task.updated":
                states.append(data["state"])

        s.local = False
        s.emit = emit
        s.ws = object()  # publish_tasks sends only to a connected client
        try:
            await s.live_start()
            agent = s.live
            await agent.tool_task("delegate", text)
            await sent.wait()
            if disconnect:
                await agent.backend.q.put(LiveEvent("closed"))
                await agent.loops[0]
            else:
                await s.live_stop()
            await asyncio.wait({s.job})
            assert s.job.cancelled() and s.tasks.active() is None
            assert states == ["active", "stopped"]
            assert s.current is None and not s.turn_busy() and not s.pending
            assert s.status == "Listening"
        finally:
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 2))


@pytest.mark.parametrize("during_query", [False, True])
def test_changed_frame_wakes_ax_without_a_table(monkeypatch, during_query):
    monkeypatch.setattr("letitcook.live.resolve.AX_POLL_S", 30)

    async def run():
        s, _ = local_session()
        started, release = asyncio.Event(), asyncio.Event()

        async def query():
            if started.is_set():
                return FIXTURE
            started.set()
            await release.wait()
            return []

        resolver = Resolver(AsyncMock(side_effect=query), None, s.ring)
        if not during_query:
            release.set()
        lookup = asyncio.create_task(resolver.find("Search field", wait_s=30))
        await started.wait()
        s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now(), changed=False))
        await asyncio.sleep(0)
        assert resolver.ax_query.await_count == 1
        s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now(), changed=True))
        release.set()
        assert (await asyncio.wait_for(lookup, 1)).x == 1036
        assert resolver.ax_query.await_count == 2 and not s.ring._waiters
        await s.close()

    asyncio.run(run())


def test_live_ignores_unchanged_and_unrelated_tables(monkeypatch):
    monkeypatch.setattr("letitcook.live.resolve.AX_POLL_S", 30)

    async def run():
        store = ElementStore()
        store.receive(dict(table="a", frame_seq=1, frame=[1280, 831], elements=[dict(FIXTURE[2], n=1)]))
        query = AsyncMock(return_value=[])
        resolver = Resolver(query, None, FrameRing(), elements=store)
        lookup = asyncio.create_task(resolver.find("Search button", wait_s=30))
        await asyncio.sleep(0)
        store.receive(dict(table="a", frame_seq=2, frame=[1280, 831], unchanged=True))
        await asyncio.sleep(0)
        store.receive(dict(table="b", frame_seq=3, frame=[1280, 831], elements=[dict(FIXTURE[4], n=1)]))
        await asyncio.sleep(0)
        lookup.cancel()
        with pytest.raises(asyncio.CancelledError):
            await lookup
        assert query.await_count == 1

    asyncio.run(run())


def test_live_ax_poll_still_finds_a_target_missing_from_the_table():
    async def run():
        store = ElementStore()
        query = AsyncMock(side_effect=[[], FIXTURE])
        resolver = Resolver(query, None, FrameRing(), elements=store)
        found = await resolver.find("second result", wait_s=0.05)
        assert found.via == "ax" and query.await_count == 2

    asyncio.run(run())


@pytest.mark.parametrize("replacement", ["running", "stopped", "failed", "refused"])
def test_late_disconnect_cleanup_does_not_turn_off_replacement(monkeypatch, replacement):
    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        await s.live_start()
        old = s.live
        closing, release = asyncio.Event(), asyncio.Event()

        async def slow_close():
            closing.set()
            await release.wait()

        old.backend.close = slow_close
        await old.backend.q.put(LiveEvent("closed"))
        try:
            await asyncio.wait_for(closing.wait(), 2)
            await s.live_stop()
            if replacement == "refused":
                s.cfg.stt = "sensevoice:small"
                s.owner = True
                with pytest.raises(ValueError, match="voice stays"):
                    await s.live_start("gemini-live:gemini-4-live")
                assert "sensevoice:small" in s.emit.await_args.kwargs["error"]
            elif replacement == "failed":
                monkeypatch.setattr(FakeLiveBackend, "connect", AsyncMock(side_effect=ValueError("new failure")))
                with pytest.raises(ValueError, match="new failure"):
                    await s.live_start()
            else:
                await s.live_start()
                assert s.live and s.live is not old
                if replacement == "stopped":
                    await s.live_stop()
            current = s.live
            before = [c.kwargs for c in s.emit.await_args_list if c.args[0] == "live.state"]
            assert before[-1]["on"] == (replacement == "running")
            release.set()
            await asyncio.wait_for(old.loops[0], 2)
            assert s.live is current
            assert [c.kwargs for c in s.emit.await_args_list if c.args[0] == "live.state"] == before
        finally:
            release.set()
            await s.live_stop()

    asyncio.run(run())


def test_live_agent_end_to_end_with_fake_backend():
    async def run():
        s, seen = local_session()
        await s.live_start()
        assert isinstance(s.live.backend, FakeLiveBackend)
        s.live.trace = []
        # utterance 1, pause, utterance 2, pause: sent like a client mic
        for chunk in (tone(0.6), silence(0.5), tone(0.6), silence(0.5)):
            for i in range(0, len(chunk), 1920):
                s.media(bytes([2]) + b"\0" * 12 + chunk[i : i + 1920])
            await asyncio.sleep(0.05)
        for _ in range(100):
            if len(s.live.backend.results) >= 3:
                break
            await asyncio.sleep(0.05)
        results = s.live.backend.results
        trace = s.live.trace
        await s.live_stop()
        return results, trace, seen

    results, trace, seen = asyncio.run(run())
    acts = [r for n, r in results if n == "act"]
    assert len(acts) == 2 and all(a["ok"] for a in acts), results
    assert acts[0]["done"][0].startswith("click 1036 568")  # search field center
    assert acts[1]["done"][0].startswith("click 952 640")  # second result center
    assert seen and any(t.get("vad") == "end" for t in trace)


def test_act_rejects_raw_coordinates_and_unknown_refs():
    async def run():
        s, _ = local_session()
        await s.live_start()
        a = s.live
        raw = await a.tool_act(["click 100 100"])
        ref = await a.tool_act(["click @t9"])
        found = await a.tool_find("Search button")
        by_ref = await a.tool_act([f"click @{found['ref']}"])
        near = await a.tool_act(["click 1200 567"])  # within 16 px of a find result
        await s.live_stop()
        return raw, ref, found, by_ref, near

    raw, ref, found, by_ref, near = asyncio.run(run())
    assert not raw["ok"] and "raw coordinates" in raw["error"]
    assert not ref["ok"] and "unknown ref" in ref["error"]
    assert found["found"] and found["via"] == "ax"
    assert by_ref["ok"] and near["ok"]


def test_live_mouse_aliases_still_need_the_visible_target():
    async def run():
        s, _ = local_session()
        await s.live_start()
        try:
            agent = s.live
            for verb in ["right click", "Double-click"]:
                raw = await agent.tool_act([verb + " 100 100"])
                assert not raw["ok"] and "raw coordinates" in raw["error"]
            found = await agent.tool_find("Search button")
            for verb in ["right click", "Double-click", "1. Right-click", "double click"]:
                by_ref = await agent.tool_act([f"{verb} @{found['ref']}"])
                assert by_ref["ok"], by_ref
            assert not (await agent.tool_draw(['right click @"Search button"']))["ok"]
        finally:
            await s.live_stop()

    asyncio.run(run())


def test_draw_tool_draws_at_found_targets_and_never_acts():
    async def run():
        s, _ = local_session()
        await s.live_start()
        a = s.live
        circle = await a.tool_draw(['circle @"Search button" 30'])
        click = await a.tool_draw(["click 10 10"])
        boxed = await a.tool_draw(["box 1 1 5 5 @x"])  # this local session has no overlay to draw it
        s.local = False
        s.capabilities.add("draw")
        s.request = AsyncMock(return_value={"ok": True, "observed": {"via": "overlay"}})
        caption = await a.tool_draw(['label 20 40 "access denied error"'])
        assert caption["ok"] and "access denied error" in caption["done"][0]
        s.request.assert_awaited_once()
        await s.live_stop()
        return circle, click, boxed, s.acted

    circle, click, boxed, acted = asyncio.run(run())
    assert circle["ok"] and circle["done"][0].startswith("circle ") and circle["done"][0].split()[3] == "30"
    assert not click["ok"] and "not a draw line" in click["error"]
    assert not boxed["ok"] and "not drawn" in boxed["done"][0]
    assert not acted


@pytest.mark.parametrize("end_ms", [300, 1800])
@pytest.mark.parametrize("samples", [480, 1024, 2400])
def test_live_skips_only_whole_zero_packets_after_the_end_of_speech(samples, end_ms):
    async def run():
        s, _ = local_session()
        s.cfg.live_silence_ms = end_ms
        await s.live_start()
        a = s.live
        forwarded = []
        seq = 0xFFFFFFF0

        async def record(pcm, rate):
            assert rate == 24000
            forwarded.append(pcm)

        async def feed(pcm):
            nonlocal seq
            assert a.feed_audio(pcm, seq)
            seq = (seq + 1) & 0xFFFFFFFF
            await asyncio.sleep(0)
            assert not a.audio_bytes

        a.backend.send_audio = record
        zero = bytes(2 * samples)
        tail = math.ceil(max(1000, end_ms + 500) * 24 / samples)
        try:
            for _ in range(math.ceil(65 * 24000 / samples)):
                await feed(zero)
            assert forwarded == [zero] * (tail + 2)  # two keepalives
            for offset in (0, 2, len(zero) - 2):
                quiet = zero[:offset] + b"\x01\x00" + zero[offset + 2 :]
                forwarded.clear()
                await feed(quiet)
                for _ in range(tail + 5):
                    await feed(zero)
                assert forwarded == [quiet] + [zero] * tail
            assert a.metrics.audio_s == pytest.approx((tail * 4 + 5) * samples / 24000)
            assert not a.feed_audio(zero, (seq + 1) & 0xFFFFFFFF)  # a gap during silence still ends Live
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("activity", ["voice", "tool", "late_voice", "between_samples"])
def test_frame_gap_wakes_on_activity_and_reads_only_the_newest_frame(activity):
    async def run():
        s = Session(Config(provider="fake", decider="fake"))
        backend = FakeLiveBackend()
        agent = LiveAgent(s, backend, None, None, idle_gap_s=30)
        waiting = asyncio.Event()
        sent = []
        gap = agent.frame_gap

        def frame_gap():
            if sent:
                if waiting.is_set():
                    assert gap() < agent.idle_gap_s, "unnecessary wake during silence"
                waiting.set()
            return gap()

        def push(n):
            s.ring.push(Frame(jpeg(n, 48), n, 48, s.clock.now()))

        async def send(frame, note=""):
            sent.append(frame.width)
            if len(sent) == 2:
                raise StopAsyncIteration
            push(80)
            return True

        agent.frame_gap = frame_gap
        backend.send_frame = send
        backend.max_fps = 25
        push(64)
        frames = asyncio.create_task(agent._frames())
        audio = asyncio.create_task(agent._audio())
        try:
            await waiting.wait()
            agent.feed_audio(bytes(1920))
            agent.feed_audio(b"\x58\x02\0\0\0\0\0\0" * 240)  # RMS 300, below the threshold
            await asyncio.sleep(0.16)
            assert sent == [64]
            push(96)
            if activity == "voice":
                agent.feed_audio(b"\x00\x20" * 960)
            elif activity == "late_voice":
                agent.feed_audio(bytes(4800) + b"\x00\x20" * 960)
            elif activity == "between_samples":
                agent.feed_audio((b"\0\0" + b"\x00\x20" * 3) * 240)
            else:
                await agent._tool(LiveEvent("tool_call", name="unknown", call_id="fixture"))
            with pytest.raises(StopAsyncIteration):
                await frames
            assert sent == [64, 96]
            assert agent.metrics.frames_sent == 1
        finally:
            frames.cancel()
            audio.cancel()
            await asyncio.gather(frames, audio, return_exceptions=True)
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 2))


def test_frame_pacing_fast_when_speaking_slow_when_idle():
    async def run():
        s, _ = local_session()
        await s.live_start()
        a = s.live
        idle = a.frame_gap()
        a.last_voice_t = s.clock.now()
        talking = a.frame_gap()
        await s.live_stop()
        return idle, talking

    idle, talking = asyncio.run(run())
    assert idle == 3.0 and talking == 1.0


@pytest.mark.parametrize(("owner", "enabled"), [(True, True), (False, True), (True, False)])
def test_live_reply_fragments_are_opt_in_and_restart_at_user_boundaries(owner, enabled):
    async def run():
        s, _ = local_session()
        s.owner = owner
        s.capabilities = {"live.delta"} if enabled else set()
        s.emit = AsyncMock()
        agent = LiveAgent(s, FakeLiveBackend(), None, None)
        try:
            for stop in ("interrupted", "activity", "turn_complete"):
                await agent._on_event(LiveEvent("transcript_out", text="abandoned"))
                await agent._on_event(LiveEvent(stop, active=True))
                if stop == "activity":
                    await agent._on_event(LiveEvent("activity", active=False))
                s.emit.reset_mock()
                parts = ["Résumé. ", "请点击搜索", "🎧", "e", "\u0301", "第一个答案。" * 200]
                for part in parts:
                    await agent._on_event(LiveEvent("transcript_out", text=part))
                assert len(agent.agent_text) <= 400
                await agent._on_event(LiveEvent("turn_complete"))
                rows = [call.kwargs for call in s.emit.await_args_list]
                assert rows[-1]["final"] and not any(r["final"] for r in rows[:-1])
                if owner and enabled:
                    restored = ""
                    for row in rows:
                        assert row["offset"] == len(restored.encode())
                        restored += row["text"]
                    assert restored == "".join(parts) and not rows[-1]["text"]
                else:
                    assert not any("offset" in r for r in rows)
                    assert rows[-1]["text"] == "".join(parts)[-400:]
        finally:
            await s.close()

    asyncio.run(run())


def test_live_delta_byte_limit_and_session_stop_restart_next_reply():
    async def run():
        s, _ = local_session()
        s.owner = True
        s.capabilities.add("live.delta")
        s.emit = AsyncMock()
        await s.live_start()
        a = s.live
        try:
            await a._on_event(LiveEvent("transcript_out", text="old"))
            await s.stop()
            for parts, offsets in [
                (["🎧" * 16383, "🎧"], [0, 65532, 65536]),
                (["a" * 65534, "界", "x"], [0, 65537]),
                (["x" * 1_000_000], [65537]),
                ([], [0]),
                (["OK"], [0, 2]),
            ]:
                s.emit.reset_mock()
                for part in parts:
                    await a._on_event(LiveEvent("transcript_out", text=part))
                await a._on_event(LiveEvent("turn_complete"))
                rows = [c.kwargs for c in s.emit.await_args_list if c.args[0] == "live.transcript"]
                assert [row["offset"] for row in rows] == offsets
                assert rows[-1]["final"] and not rows[-1]["text"]
        finally:
            await s.close()

    asyncio.run(run())


def test_live_keeps_only_the_display_tail_and_bounded_diagnostics_by_default():
    async def run():
        s, _ = local_session()
        await s.live_start()
        agent = s.live
        s.emit = AsyncMock()
        try:
            for i in range(12):
                for kind in ("transcript_in", "transcript_out"):
                    await agent._on_event(LiveEvent(kind, text=str(i) * 500))
                    assert s.emit.await_args.kwargs["text"] == (str(i) * 500)[-400:]
                await agent._on_event(LiveEvent("error", text=str(i)))
            assert len(agent.agent_text) == len(agent.user_text) == 400
            await agent._on_event(LiveEvent("transcript_in", text="final words", final=True))
            await agent._on_event(LiveEvent("turn_complete"))
            assert not agent.user_text and not agent.agent_text
            await agent._tool(LiveEvent("tool_call", name="say", args={"text": "an ephemeral reply"}))
            assert agent.trace is None and agent.metrics.tool_calls == 1
            assert len(agent.metrics.errors) == 5
            assert agent.summary()["errors"] == ["7", "8", "9", "10", "11"]
            assert "ephemeral" not in repr(agent.metrics)
        finally:
            await s.close()

    asyncio.run(run())


def test_late_live_audio_cannot_reach_push_to_talk_or_early_transcription():
    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        s.feed_early = Mock()
        live = HEADER.pack(4, 0, 1) + tone(0.04)
        try:
            await s.live_start()
            state = next(c.kwargs for c in s.emit.await_args_list if c.args[0] == "live.state")
            assert state["audio_kind"] == 4
            agent = s.live
            agent.backend.send_audio = AsyncMock()
            await s.receive(live)
            await asyncio.sleep(0)
            agent.backend.send_audio.assert_awaited_once_with(live[HEADER.size :], 24000)
            await agent.backend.q.put(LiveEvent("closed"))
            await asyncio.wait_for(agent.loops[0], 2)
            await s.receive(live)
            assert s.live is None and not s.audio
            s.feed_early.assert_not_called()
            await s.receive(HEADER.pack(2, 1, 2) + b"ab")
            await s.receive(live)
            assert s.audio == b"ab"
            s.feed_early.assert_called_once_with(b"ab")
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("request_text", "stop"),
    [("stop the timer", "Stop right now!"), ("停止计时器", "请先停一下"), ("don't stop", "停止！")],
)
def test_spoken_stop_is_a_complete_command_and_only_fresh_screens_resume(request_text, stop):
    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        s.emit_media = AsyncMock()
        sent, heard = asyncio.Queue(), asyncio.Event()

        async def send(f, note=""):
            sent.put_nowait((f.seq, note))
            return True

        await s.live_start(speak=True)
        a = s.live
        a.backend.max_fps, a.idle_gap_s, a.backend.idle_s = 1000, 0, 100
        a.backend.send_frame = send
        a.backend.send_audio = AsyncMock(side_effect=lambda *_: heard.set())
        a.tool_act = AsyncMock(return_value={"ok": True})
        first = s.ring.newest()
        first.meta.update(client_ts=100, captured=100, meta_received=True)
        late = LiveEvent("tool_call", call_id="late", name="act", args={"lines": ["press return"]})

        async def say(text, final=True):
            await a._on_event(LiveEvent("transcript_in", text=text, final=final))

        try:
            assert await sent.get() == (first.seq, "")
            await say("stop", False)
            await say(request_text)
            assert not a.frame_task.done()
            await a._on_event(LiveEvent("transcript_out", text="Almost"))
            a.refs["t1"] = object()
            await say(stop)
            assert s.live is a and a.frame_task.cancelled() and not a.refs
            assert any(c.kwargs.get("interrupted") for c in s.emit.await_args_list)
            s.emit.reset_mock()
            assert a.feed_audio(silence(0.01))
            await heard.wait()
            s.ring.push(Frame(jpeg(64, 48), 64, 48, s.clock.now(), meta={"client_ts": 101, "captured": 101}))
            await say("go", False)
            await say("[BLANK_AUDIO]")
            assert a.frame_task.cancelled()
            await a._on_event(LiveEvent("transcript_out", text="late"))
            await a._on_event(LiveEvent("audio_out", audio=tone(0.01)))
            await a._on_event(LiveEvent("turn_complete"))
            await a._on_event(late)
            await say(request_text)
            await asyncio.gather(*a.tasks)
            assert not a.agent_text and not any(c.kwargs.get("role") == "agent" for c in s.emit.await_args_list)
            s.emit_media.assert_not_awaited()
            assert not a._answered["late"]["ok"]
            await a._on_event(late)
            await a._on_event(LiveEvent("tool_call", call_id="new", name="act", args=late.args))
            await a._on_event(LiveEvent("tool_call", call_id="status", name="task", args={"op": "status"}))
            await a._tool_tasks["status"]
            assert a._answered["status"]["ok"]
            # JPEG arrived after the request but its pixels were recorded during the pause.
            stale = s.ring.push(Frame(first.jpeg, 1280, 831, s.clock.now(), meta={"client_ts": 102}))
            await asyncio.sleep(0)
            assert not a._ready(stale)
            stale.meta.update(meta_received=True, captured=100.5)
            s.ring.notify()
            await asyncio.sleep(0)
            assert not a._ready(stale) and sent.empty()
            a.tool_act.assert_not_awaited()
            # Even unchanged pixels must go as a new full screen, without the old crop reference.
            fresh = s.ring.push(
                Frame(
                    first.jpeg,
                    1280,
                    831,
                    s.clock.now(),
                    meta={"client_ts": 103, "captured": 103, "meta_received": True},
                )
            )
            assert await sent.get() == (fresh.seq, "")
            await asyncio.gather(*a.tasks)
            a.tool_act.assert_awaited_once_with(**late.args)
        finally:
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 3))


def test_stop_cancels_a_pending_upload_and_tools_before_their_first_step():
    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        uploading, cancelled = asyncio.Event(), asyncio.Event()

        async def send(*args):
            uploading.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        await s.live_start()
        a = s.live
        a.backend.send_frame = send
        a.tool_act = AsyncMock()
        try:
            await uploading.wait()
            await a._on_event(LiveEvent("tool_cancel", args={"ids": ["early"]}))
            await a._on_event(LiveEvent("tool_call", call_id="early", name="act"))
            await asyncio.gather(*a.tasks)
            assert a.backend.results == [("act", {"ok": False, "error": "cancelled"})]
            for i in range(80):
                await a._on_event(LiveEvent("tool_call", call_id=str(i), name="act"))
            await a._on_event(LiveEvent("tool_cancel", args={"ids": list(range(79))}))
            await a._on_event(LiveEvent("transcript_in", text="stop", final=True))
            await cancelled.wait()
            a.tool_act.assert_not_awaited()
            assert len(a._answered) == 64 and not a.tasks and not a._cancelled_calls
            assert "79" in a._answered and not a._answered["79"]["ok"]
        finally:
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 3))


@pytest.mark.parametrize("typed", [False, True])
def test_live_protocol_events_route_audio_and_stop(typed):
    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, m):
            self.sent.append(m)

    async def run():
        s, _ = local_session()
        s.ws, s.local = WS(), False
        await s.receive(json.dumps({"type": "live.start", "data": {}}))
        s.media(bytes([2]) + b"\0" * 12 + tone(0.04))
        await asyncio.sleep(0.05)
        heard = s.live.metrics.audio_s
        try:
            if typed:
                await s.receive(json.dumps({"type": "input.text.append", "data": {"text": "please stop"}}))
            else:
                await s.receive(
                    json.dumps(
                        {"type": "computer.input.nack", "data": {"scope": "escape", "cmd_ids": [], "released": []}}
                    )
                )
            types = [json.loads(m)["type"] for m in s.ws.sent if isinstance(m, str)]
            return heard, s.live, types, len(s.audio)
        finally:
            await s.close()

    heard, live, types, buffered = asyncio.run(run())
    assert heard > 0 and buffered == 0  # live audio is not buffered for push-to-talk
    assert live is None  # Esc twice ends the live session
    assert types.count("live.state") == 2


@pytest.mark.parametrize(
    ("data", "voiced"),
    [({}, False), ({"speak": False}, False), ({"speak": "yes"}, False), ({"speak": True}, True)],
)
def test_live_voice_reaches_the_client_only_when_it_asked_for_it(data, voiced):
    # Spoken replies are opt-in and off by default: the model's voice (0x03)
    # goes out only after live.start with speak: true. Transcripts always do.
    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, m):
            self.sent.append(m)

    async def run():
        s, _ = local_session()
        s.ws, s.local = WS(), False
        await s.receive(json.dumps({"type": "live.start", "data": data}))
        try:
            await s.live.backend.q.put(LiveEvent("audio_out", audio=b"\x01\x02" * 8))
            await s.live.backend.q.put(LiveEvent("transcript_out", text="Done."))
            for _ in range(100):
                if any(isinstance(m, str) and json.loads(m)["type"] == "live.transcript" for m in s.ws.sent):
                    break
                await asyncio.sleep(0.01)
            return [m[0] for m in s.ws.sent if isinstance(m, bytes)], s.ws.sent
        finally:
            await s.live_stop()

    voice, sent = asyncio.run(run())
    assert any(isinstance(m, str) and json.loads(m)["type"] == "live.transcript" for m in sent)
    assert voice == ([3] if voiced else [])


@pytest.mark.parametrize("complete_after_interrupt", [False, True])
def test_live_interruption_discards_the_unfinished_reply(complete_after_interrupt):
    async def run():
        s = Session(Config(provider="fake:scripted", decider="local", grounder=""), ws=AsyncMock())
        agent = LiveAgent(s, FakeLiveBackend(), None, None)
        agent.trace = []
        try:
            await agent._on_event(LiveEvent("transcript_out", text="I was going to "))
            await agent._on_event(LiveEvent("interrupted"))
            # OpenAI follows cancellation with turn_complete. Gemini can send the next reply first.
            if complete_after_interrupt:
                await agent._on_event(LiveEvent("turn_complete"))
            await agent._on_event(LiveEvent("transcript_out", text="Okay, "))
            await agent._on_event(LiveEvent("transcript_out", text="I stopped."))
            await agent._on_event(LiveEvent("turn_complete"))
        finally:
            await s.close()
        return agent, [json.loads(c.args[0]) for c in s.ws.send.await_args_list]

    agent, events = asyncio.run(run())
    assert [(e["type"], e["data"]) for e in events] == [
        ("live.transcript", {"role": "agent", "text": "I was going to ", "final": False}),
        ("live.activity", {"who": "agent", "active": False, "interrupted": True}),
        ("live.transcript", {"role": "agent", "text": "Okay, ", "final": False}),
        ("live.transcript", {"role": "agent", "text": "Okay, I stopped.", "final": False}),
        ("live.transcript", {"role": "agent", "text": "Okay, I stopped.", "final": True}),
    ]
    assert agent.metrics.interrupts == 1
    assert [entry["agent"] for entry in agent.trace if "agent" in entry] == ["Okay, I stopped."]


@pytest.mark.parametrize("complete_after_interrupt", [False, True])
def test_live_discarded_reply_never_runs_or_reaches_the_gate(monkeypatch, complete_after_interrupt):
    # An interrupted reply that reads like commands is only display text: it
    # never becomes a command, never reaches the safety gate, and the next
    # turn's tool call runs only its own line. The act path scores every
    # command with SafetyGate.assess (check is not on that path), so the spy
    # sits on assess and the tool call runs the real Session.live_act.
    from letitcook.safety.gate import SafetyGate

    assessed: list[str] = []
    real_assess = SafetyGate.assess

    async def spy_assess(self, cmd, *args, **kwargs):
        assessed.append(cmd.as_written)
        return await real_assess(self, cmd, *args, **kwargs)

    monkeypatch.setattr(SafetyGate, "assess", spy_assess)

    async def run():
        s, _ = local_session()
        s.ws = AsyncMock()
        acted: list[list[str]] = []
        real_live_act = s.live_act

        async def live_act(lines):
            acted.append(list(lines))
            return await real_live_act(lines)

        s.live_act = live_act
        agent = LiveAgent(s, FakeLiveBackend(), None, None)
        agent.trace = []
        try:
            await agent._on_event(LiveEvent("transcript_out", text='click 10 10\ntype "rm -rf ~"\n'))
            await agent._on_event(LiveEvent("interrupted"))
            if complete_after_interrupt:
                await agent._on_event(LiveEvent("turn_complete"))
            await asyncio.gather(*list(agent.tasks))
            assert agent.agent_text == ""
            assert acted == [] and assessed == [] and agent.metrics.tool_calls == 0

            # Next turn: a real tool call and a fresh reply.
            await agent._on_event(LiveEvent("tool_call", name="act", args={"lines": ["press tab"]}, call_id="c1"))
            await asyncio.gather(*list(agent.tasks))
            await agent._on_event(LiveEvent("transcript_out", text="Done."))
            await agent._on_event(LiveEvent("turn_complete"))
        finally:
            await s.close()
        return agent, acted, [json.loads(c.args[0]) for c in s.ws.send.await_args_list]

    agent, acted, events = asyncio.run(run())
    assert acted == [["press tab"]]
    # The spy is live on the act path: the real tool call is assessed, alone.
    assert assessed == ["press tab"]
    assert agent.metrics.tool_calls == 1 and [c["tool"] for c in agent.trace if "tool" in c] == ["act"]
    finals = [e["data"]["text"] for e in events if e["type"] == "live.transcript" and e["data"].get("final")]
    assert finals == ["Done."]
    assert [entry["agent"] for entry in agent.trace if "agent" in entry] == ["Done."]
    assert not any("rm -rf" in json.dumps(entry) for entry in agent.trace)
    assert not any("rm -rf" in json.dumps(e) for e in events if e["type"] != "live.transcript")


def test_scripted_models_need_dry_run_or_a_declared_target_app():
    async def run():
        s, _ = local_session()
        s.local = False
        s.modes = {"dry-run", "background", "drive"}
        s.mode = "background"
        out = {"dry": s.scripted_ok("dry-run"), "bg_no_target": s.scripted_ok("background")}
        await s.live_start()
        out["live_act_no_target"] = await s.live_act(["press enter"])
        s.target_app = "FixtureApp"
        out["bg_target"] = s.scripted_ok("background")
        s.consent = True
        out["drive_target"] = s.scripted_ok("drive")
        await s.live_stop()
        return out

    out = asyncio.run(run())
    assert out["dry"] and not out["bg_no_target"] and out["bg_target"] and not out["drive_target"]
    assert out["live_act_no_target"][0].startswith("denied")


def locate(*parts, space="pixels"):
    async def stream(msgs, **kwargs):
        assert ("0-1000 grid" if space == "norm1000" else "1000x800") in msgs[-1].content
        for part in parts:
            yield part

    g = ProviderGrounder.__new__(ProviderGrounder)
    g.provider = Mock(coordinate_space=space, stream=stream, timing=None)
    g.calls = g.input_tokens = g.output_tokens = 0
    return asyncio.run(g.locate("Search", Frame(b"image", 1000, 800, 0)))


def test_grounder_follows_the_provider_coordinate_space():
    assert locate("click 500 500", space="norm1000") == (500, 400)
    assert locate("click 500 500") == (500, 500)
    assert locate("click 1000 900", space="norm1000") == (999, 720)
    assert locate("click 1001 900", space="norm1000") is None


@pytest.mark.parametrize(
    "parts",
    [
        ['say "not found"\nclick 2 3'],
        ["click 2 3\n", "click 2 4"],
        ["click 2 3\n", 'say "unsure"'],
        ["move 4 5"],
        ["double 4 5"],
        ["click 1 2 right"],
        ["click 1000 799"],
        ["click 1 800"],
        ["click 1 -0.1"],
        ["click 1 2", " " * 256],
        [Delta("click 1 2", 0), Delta("4", 10)],
        [Delta("click 1 2", 0), Delta("4", 8)],
        [Delta("click 1 2", 0), Delta("click 1 4", 0, 1)],
        [Delta("click 1 2", 0), Delta("click 1", 0, 1)],
    ],
)
def test_grounder_never_uses_a_partial_or_contradictory_reply(parts):
    assert locate(*parts) is None


def test_grounder_recovers_a_single_unambiguous_coordinate_from_ordered_offsets():
    assert locate("cli", "ck 10", " 12\n") == (10, 12)
    assert locate(Delta(" 12\n", 8), Delta("click 10", 0), Delta("click 10", 0)) == (10, 12)
    assert locate(Delta("click 10", 0), Delta("click 10 12", 0, 1)) == (10, 12)


@pytest.mark.parametrize(
    "name",
    [
        'button "Send (ok)"',
        'button "Delete (ok, undo)"',
        'link "Pay now (ok)"',
        'button "A (ok"',
        'button "Send (ok) \\" (not confirmed',
        "Send (ok) \\",
        "Send (ok)\\\\",
        "\\",
        '(ok) \\"',
        'button "nested (ok)" (pointer done',
    ],
)
def test_tool_act_stops_after_a_refused_confirm_on_a_name_that_says_ok(monkeypatch, name):
    from letitcook.commands import quote
    from letitcook.safety.gate import SafetyGate, Verdict

    async def run():
        async with mac_session() as s:
            s.modes, s.mode, s.target_app = {"background"}, "background", "Fixture"
            reason = "target is button " + quote(name)
            assess = AsyncMock(return_value=Verdict("confirm", reason))
            monkeypatch.setattr(SafetyGate, "assess", assess)
            s.confirm = AsyncMock(return_value=False)
            s.request = AsyncMock()
            agent = LiveAgent(s, FakeLiveBackend(), None, None)
            out = await agent.tool_act(["press tab", "press right"])
            assert not out["ok"] and "not confirmed" in out["error"]
            assert len(out["done"]) == agent._turn == 1
            assess.assert_awaited_once()
            s.confirm.assert_awaited_once()
            s.request.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("status", ["done", "pressed", "error", "timeout", "impossible", "stopped"])
def test_live_pointer_uses_its_result_even_when_detail_looks_like_success(status):
    from letitcook.point.dexter import PointResult

    async def run():
        async with mac_session() as s:
            result = PointResult(status, detail='button "Send (ok)" (pointer done')
            s.pointer = lambda: Mock(name="fixture", point=AsyncMock(return_value=result))
            s.request = AsyncMock(return_value={"ok": True})
            agent = LiveAgent(s, FakeLiveBackend(), None, None)
            reply = await agent.tool_act(['point "go"', "press tab"])
            ok = status in ("done", "pressed")
            assert reply["ok"] is ok and s.request.await_count == int(ok)

    asyncio.run(run())


@pytest.mark.parametrize("line", ["press tab", "press cmd+tab"])
def test_pointer_cleanup_cannot_mask_a_failed_or_denied_step(line):
    from letitcook.point.dexter import PointResult

    async def run():
        async with mac_session() as s:
            s.modes, s.mode, s.target_app = {"background"}, "background", "Fixture"
            s.confirm = AsyncMock(return_value=True)
            sent = []

            async def request(*args, cmds, **kwargs):
                sent.append(cmds[0]["line"])
                return {"ok": False, "error": "not active (ok"} if sent[-1] == line else {"ok": True}

            async def point(text, dispatch, **kwargs):
                assert await dispatch("move 3 4") and await dispatch("hold mouse")
                assert not await dispatch(line)
                return PointResult("done")

            s.request = request
            s.pointer = lambda: Mock(name="fixture", point=point)
            agent = s.live = LiveAgent(s, FakeLiveBackend(), None, None)
            result = await agent.tool_act(['point "go"', "press right"])
            denied = line == "press cmd+tab"
            assert sent == ["move 3 4", "hold mouse"] + ([] if denied else [line]) + ["move 3 4", "release mouse"]
            assert not result["ok"] and result["error"].startswith("denied:" if denied else "error:")
            assert agent._turn == 1 and agent.last_action[1] is None

    asyncio.run(run())


@pytest.mark.parametrize("case", ["approved", "declined", "timeout", "failed", "accepted"])
def test_live_pointer_review_preserves_its_caller_and_protects_queued_keys(monkeypatch, case):
    from letitcook.point.dexter import DexterPointer
    from letitcook.safety.gate import SafetyGate, Verdict
    from test_pointer import dexter, masked_jpeg, ring_with, rows

    review = case in ("approved", "declined")
    if case == "timeout":
        monkeypatch.setattr("letitcook.point.dexter.STEP_TIMEOUT_S", 0.025)
    if review:
        monkeypatch.setattr(SafetyGate, "assess", AsyncMock(return_value=Verdict("confirm", "check target")))

    async def run():
        sent = []
        steps = [(rows(0.3, 0.3, left=(1, 0, 0, 0)), None), (rows(0.5, 0.5), "complete")]
        async with asyncio.timeout(3), dexter(steps) as (_, connect), mac_session() as s:
            s.modes, s.mode, s.target_app = {"background"}, "background", "Fixture"
            s.ring = ring_with(masked_jpeg())
            s.pointer = lambda: DexterPointer("ws://localhost/ws", connect=connect)
            a = s.live = LiveAgent(s, FakeLiveBackend(), None, None)

            async def request(key, kind, timeout, **data):
                if kind == "confirm.request":
                    assert a.reviewing
                    await asyncio.sleep(0)
                    # Return also requires review if the focused field is unknown.
                    return case in ("approved", "accepted")
                sent.append(data["cmds"][0]["line"])
                if case == "timeout":
                    await asyncio.Future()
                return {"ok": False, "error": "field gone"} if case == "failed" else {"ok": True}

            s.request = request
            for key, line in (("a", 'point "Select it"'), ("b", "press return")):
                await a._on_event(LiveEvent("tool_call", name="act", call_id=key, args={"lines": [line]}))
            await asyncio.gather(*a.tasks, return_exceptions=True)
            assert a._answered["a"]["ok"] == (case in ("accepted", "approved"))
            assert a._answered["b"]["ok"] == (case == "accepted"), (a._answered, sent)
            assert a.restate == (case == "timeout")
            assert sent == (
                {"declined": [], "accepted": ["click 140 106", "press return"]}.get(case, ["click 140 106"])
            )
            assert not s.acting and not s.pending

    asyncio.run(run())


def test_receipt_text_never_overrides_a_skipped_denied_or_missing_action():
    async def run():
        async with mac_session() as s:
            agent = LiveAgent(s, FakeLiveBackend(), None, None)
            s.request = AsyncMock(return_value={"ok": True})
            s.modes, s.mode = {"guide"}, "guide"
            refused = await agent.tool_act(["press escape", "press tab"])
            assert not refused["ok"] and "refused:" in refused["error"]
            s.request.assert_not_awaited()

            s.modes, s.mode = {"dry-run"}, "dry-run"
            s.frames_held = "field label (ok)"
            held = await agent.tool_act(["press tab"])
            assert not held["ok"] and "held:" in held["error"]
            s.request.assert_not_awaited()
            s.frames_held = None
            s.request.return_value = None
            missing = await agent.tool_act(["press tab", "press right"])
            assert not missing["ok"] and len(missing["done"]) == 1

    asyncio.run(run())


def test_tool_act_does_not_stop_after_typing_error_or_denial_text():
    async def run():
        async with mac_session() as s:
            agent = s.live = LiveAgent(s, FakeLiveBackend(), Resolver(None, None, s.ring, None), None)
            s.request = AsyncMock(return_value={"ok": True})
            typed = await agent.tool_act(['type "busy"', 'type "error log"', 'type "access denied"', "press tab"])
            assert typed["ok"] and len(typed["done"]) == s.request.await_count == 4
            assert (await s.live_act(["click 1 2"])).status == "ok"
            assert agent.last_action[1] is not None
            label = ['label 2 4 "access denied error"']
            assert not (await agent.tool_draw(label))["ok"]
            assert not agent._turn and agent.last_action[1] is None
            s.capabilities.add("draw")
            drawn = await agent.tool_draw(label)
            assert drawn["ok"] and json.loads(json.dumps(drawn)) == drawn
            s.request.return_value = {"ok": False, "error": "not drawn (ok"}
            assert not (await agent.tool_draw(label))["ok"]

    asyncio.run(run())


def test_live_act_blocks_another_turn_until_it_finishes():
    async def run():
        s, _ = local_session()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def fresh():
            entered.set()
            await release.wait()

        s.fresh = fresh
        first = asyncio.create_task(s.live_act(["press escape"]))
        await entered.wait()
        assert s.acting
        second = await s.live_act(["press tab"])
        with pytest.raises(ValueError, match="busy"):
            await s.start("scroll down")
        release.set()
        done = await first
        assert not s.acting
        s.idle()
        s.job = asyncio.create_task(asyncio.Event().wait())
        try:
            busy = await s.live_act(["press escape"])
        finally:
            s.job.cancel()
        return second, done, busy

    second, done, busy = asyncio.run(run())
    assert second[0].startswith("busy")
    assert done[-1].startswith("press escape") and "(ok" in done[-1]
    assert busy[0].startswith("busy") and not busy[0].startswith("press")


def test_live_batch_holds_the_turn_between_lines():
    """Public #85 / #302: the turn is held across every line of one act call,
    including the target lookup between two lines. Nothing else acts there."""

    async def run():
        s, _ = local_session()
        await s.live_start()
        agent = s.live
        between, release = asyncio.Event(), asyncio.Event()
        real_resolve = agent._resolve_line
        calls = []

        async def resolve(line, **kwargs):
            calls.append(line)
            if len(calls) == 2:  # after line 1 ran, before line 2
                between.set()
                await release.wait()
            return await real_resolve(line, **kwargs)

        agent._resolve_line = resolve
        batch = asyncio.create_task(agent.tool_act(["press escape", "press tab"]))
        try:
            async with asyncio.timeout(3):
                await between.wait()
                assert s.acting
                for text in ("scroll down", "research cats"):  # an instant command, a planned task
                    with pytest.raises(ValueError, match="busy"):
                        await s.start(text, user=True)
                assert not (await agent.tool_task("delegate", "research cats"))["ok"]
                other = await asyncio.create_task(s.live_act(["press return"]))
                assert other[0].startswith("busy")
                with pytest.raises(ValueError, match="busy"):
                    await s.insert_answer("hello")
                release.set()
                out = await batch
            assert out["ok"] and len(out["done"]) == 2, out
            assert not s.acting and s.acting_owner is None
            s.idle()
        finally:
            batch.cancel()
            await asyncio.gather(batch, return_exceptions=True)
            await s.close()

    asyncio.run(run())


def live_confirm_session(monkeypatch):
    """A Background session bound to FixtureApp whose gate asks about every
    line, with a fake client that records what it is sent."""
    from letitcook.safety.gate import SafetyGate, Verdict
    from letitcook.server import dispatch

    async def risky(self, cmd, frame=None, context="", under="", targets=(), held=(), app=None):
        return Verdict("confirm", "risk 0.90 >= 0.6", 0.9)

    monkeypatch.setattr(SafetyGate, "assess", risky)
    monkeypatch.setattr(dispatch, "SCRIPTED_VENDORS", set())
    s, _ = local_session()
    s.local, s.target_app, s.capture_mode = False, "FixtureApp", "app"
    s.modes, s.mode = {"dry-run", "background"}, "background"
    sent = asyncio.Queue()

    async def emit(kind, **data):
        sent.put_nowait((kind, data))

    s.emit = emit
    return s, sent


async def next_of(sent, kind):
    while True:
        k, data = await sent.get()
        if k == kind:
            return data
        assert k != "computer.commands", data  # nothing reaches the app first


@pytest.mark.parametrize("wait_for", ["receipt", "working", "target"])
@pytest.mark.parametrize("swallow", [False, True])
def test_speech_interrupts_live_input_even_if_a_dependency_returns_late(wait_for, swallow):
    async def run():
        s, _ = local_session()
        s.local, s.target_app, s.capture_mode = False, "FixtureApp", "app"
        s.modes, s.mode = {"dry-run", "background"}, "background"
        pending, finish, sent = asyncio.Event(), asyncio.Event(), []

        async def stall():
            pending.set()
            try:
                await finish.wait()
            except asyncio.CancelledError:
                if not swallow:
                    raise

        async def emit(kind, **data):
            if kind == "computer.commands":
                cmd = data["cmds"][0]
                sent.append(cmd["line"])
                if wait_for == "receipt":
                    await stall()
                s.resolve(cmd["cmd_id"], {"ok": True, "at": 10, "observed": {"via": "pid-events"}})
            elif kind == "confirm.request":
                s.resolve(data["confirm_id"], True)
            elif wait_for == "working" and kind == "computer.label.updated" and data["label"] == "Working":
                await stall()

        async def target():
            await stall()
            return FIXTURE

        s.emit, s.ax_query = emit, target
        await s.live_start()
        a = s.live
        line = 'click @"Search button"' if wait_for == "target" else "press tab"
        call = LiveEvent("tool_call", name="act", args={"lines": [line, "press right"]})  # No call ID.
        queued = LiveEvent("tool_call", name="act", args={"lines": ["press down"]}, call_id="old")
        try:
            await a._on_event(call)
            await pending.wait()
            await a._on_event(queued)
            await a._on_event(LiveEvent("activity", active=True))
            await a._on_event(LiveEvent("activity", active=False))
            finish.set()
            await asyncio.gather(*a.tasks, return_exceptions=True)
            await a._on_event(queued)
            await asyncio.gather(*a.tasks)
            assert not s.pending and not s.acting
            assert sent == (["press tab"] if wait_for == "receipt" else [])
            assert len(a.backend.results) == 3
            assert all(not r["ok"] and r["interrupted"] for _, r in a.backend.results)
            await a._on_event(LiveEvent("tool_call", name="act", args={"lines": ["press up"]}, call_id="new"))
            await asyncio.gather(*a.tasks)
            assert sent[-1] == "press up" and a.backend.results[-1][1]["ok"]
        finally:
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 3))


@pytest.mark.parametrize("block", ["speaking", "before", "interrupted", "Click Send, no wait", "打开日历，不，算了"])
def test_interrupted_tools_cannot_start_late_or_return_on_replay(block):
    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        a = LiveAgent(s, FakeLiveBackend(), None, None)
        calls = [("act", {}), ("draw", {}), ("say", {}), ("task", {"op": "delegate"}), ("task", {"op": "add"})]
        for name, _ in calls:
            setattr(a, f"tool_{name}", AsyncMock(return_value={"ok": True}))
        if block == "speaking":
            await a._on_event(LiveEvent("activity", active=True))
        elif block not in {"before", "interrupted"}:
            await a._on_event(LiveEvent("transcript_in", text=block, final=True))
            await a._on_event(LiveEvent("activity", active=False))
            await a._on_event(LiveEvent("transcript_in", text="[BLANK_AUDIO]", final=True))
        for i, (name, args) in enumerate(calls):
            await a._on_event(LiveEvent("tool_call", name=name, call_id=str(i), args=args))
        if block == "before":
            await a._on_event(LiveEvent("activity", active=True))
        if block == "interrupted":
            await a._on_event(LiveEvent("interrupted"))
        # No task has started yet. A new request cannot authorize the previous calls.
        await a._on_event(LiveEvent("transcript_in", text="Click the No button", final=True))
        await asyncio.gather(*a.tasks, return_exceptions=True)
        for name, _ in calls:
            getattr(a, f"tool_{name}").assert_not_awaited()
        assert len(a.backend.results) == len(calls) and all(r["interrupted"] for _, r in a.backend.results)
        await a._on_event(LiveEvent("tool_call", name="act", call_id="new"))
        await asyncio.gather(*a.tasks)
        a.tool_act.assert_awaited_once()
        await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("stop", ["manual", "spoken", "activity", "interrupted", "correction"])
def test_a_pending_live_confirmation_blocks_every_other_action_and_stop_clears_it(monkeypatch, stop):
    async def run():
        s, sent = live_confirm_session(monkeypatch)
        await s.live_start()
        try:
            async with asyncio.timeout(5):
                # Through Live's own tool dispatch, as the model calls it.
                call = LiveEvent(
                    "tool_call", call_id="a1", name="act", args={"lines": ['type "pay now"', "press return"]}
                )
                await s.live._on_event(call)
                (act,) = s.live.tasks
                ask = await next_of(sent, "confirm.request")
                assert ask["confirm_id"] in s.pending and s.acting
                # Typed request, instant command, delegate, another Live act or draw, insert, MCP act, mode change.
                for text in ("scroll down", "send the invoice"):
                    with pytest.raises(ValueError, match="busy"):
                        await s.start(text, user=True)
                assert not (await s.live.tool_task("delegate", "send the invoice"))["ok"]
                assert (await asyncio.create_task(s.live_act(["press return"])))[0].startswith("busy")
                # A valid Live draw is refused immediately. Nothing is drawn or asked.
                await s.live._on_event(
                    LiveEvent("tool_call", call_id="d1", name="draw", args={"lines": ["box 1 1 20 20"]})
                )
                (drawing,) = s.live.tasks - {act}
                await drawing
                assert s.live._answered["d1"] == INTERRUPTED and s.acting_owner is act
                assert not act.done() and ask["confirm_id"] in s.pending
                with pytest.raises(ValueError, match="busy"):
                    await s.insert_answer("hello")
                with pytest.raises(ValueError, match="busy"):
                    await s.call("act", lines=["press return"])
                with pytest.raises(ValueError, match="busy"):
                    await s.call("set_mode", mode="dry-run")
                if stop == "spoken":
                    await s.live._on_event(LiveEvent("transcript_in", text="请停止！", final=True))
                elif stop == "manual":
                    await s.stop()
                else:
                    event = LiveEvent(stop, active=True)
                    if stop == "correction":
                        event = LiveEvent("transcript_in", text="不要打开日历", final=True)
                    await s.live._on_event(event)
                    await s.live._on_event(LiveEvent("interrupted"))
                    await asyncio.sleep(0)
                    assert ask["confirm_id"] not in s.pending
                    await asyncio.gather(act, drawing, return_exceptions=True)
                    assert s.status == "Listening"
                    assert all(r.get("interrupted") for _, r in s.live.backend.results)
                # The turn is free and the question is gone.
                assert act.done() and drawing.done() and not s.acting and ask["confirm_id"] not in s.pending
                s.idle()
                # A late "yes" for the dropped question runs nothing.
                await s.receive(
                    json.dumps(dict(type="confirm.reply", data=dict(confirm_id=ask["confirm_id"], approved=True)))
                )
                await asyncio.sleep(0.05)
            assert not s.acted
            assert all(k != "computer.commands" for k, _ in list(sent._queue))
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("spoken", [False, True])
def test_live_stop_tool_cancels_delegated_job_and_allows_followup(spoken):
    """Ported from public #287 (Theskr142): `task stop` is itself a Live tool;
    stopping must not cancel the stop call and leave the session busy."""

    async def run():
        s, _ = local_session()
        commands = asyncio.Queue()

        async def emit(kind, **data):
            if kind == "computer.commands":
                commands.put_nowait(data["cmds"][0])

        s.local, s.emit = False, emit  # Fake client, withhold the first acknowledgement.
        await s.live_start()
        try:
            async with asyncio.timeout(3):
                task = await s.live.tool_task("delegate", "scroll down")
                first = await commands.get()
                # Asking for progress while the planner works is not a stop command.
                await s.live._on_event(LiveEvent("activity", active=True))
                await s.live._on_event(LiveEvent("interrupted"))
                await asyncio.sleep(0)
                assert not s.job.cancelling() and s.pending
                # A valid draw line while the delegated task holds the turn is refused as busy.
                drawn = await s.live.tool_draw(["box 1 1 20 20"])
                assert not drawn["ok"] and drawn["done"][0].startswith("busy"), drawn
                # Dispatch through Live so the stop call itself is in the set of active tools.
                if spoken:
                    await s.live._on_event(LiveEvent("transcript_in", text="Stop!", final=True))
                else:
                    await s.live._on_event(LiveEvent("tool_call", call_id="stop", name="task", args={"op": "stop"}))
                await asyncio.gather(*s.live.tasks, return_exceptions=True)
                assert s.live.backend.results == ([] if spoken else [("task", {"ok": True})])
                assert s.job.cancelled() and not s.pending and not s.stopping
                assert (await s.call("task_status", id=task["task_id"]))["state"] == "stopped"

                # The next action needs a frame strictly newer than the stop.
                s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now() + 0.1))
                await s.start("scroll up")
                second = await commands.get()
                assert second["cmd_id"] != first["cmd_id"]
                ack = dict(cmd_id=second["cmd_id"], at=1, ok=True)
                await s.receive(json.dumps(dict(type="computer.command.results", data=dict(results=[ack]))))
                await s.job
                assert [line for _, _, line in s.acted] == [second["line"]]
                s.idle()
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("end", ["approve", "refuse", "spoken", "close"])
def test_live_confirmation_stops_uploads_until_a_new_full_frame(monkeypatch, end):
    async def run():
        s, sent = live_confirm_session(monkeypatch)
        s.emit_media = AsyncMock()
        await s.live_start(speak=True)
        a = s.live
        a.backend.max_fps, a.idle_gap_s, a.backend.idle_s = 1000, 0, 100
        a.backend.send_audio = AsyncMock()
        frames = asyncio.Queue()
        a.refs["t1"] = object()

        async def upload(frame, note=""):
            frames.put_nowait((frame.seq, note))
            return True

        def push(ts, captured):
            metadata = dict(client_ts=ts, captured=captured, meta_received=True)
            return s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now(), meta=metadata))

        a.backend.send_frame = upload
        a.tool_find = AsyncMock()
        try:
            assert await frames.get() == (s.ring.seq, "")
            await a._on_event(LiveEvent("tool_call", name="act", call_id="a", args={"lines": ["press tab"]}))
            prompt = await next_of(sent, "confirm.request")
            waiting = push(10, 10)
            assert not a.refs and not a._ready(waiting)
            assert a.feed_audio(silence(0.02))
            await asyncio.sleep(0)
            a.backend.send_audio.assert_awaited_once()
            await a._on_event(LiveEvent("audio_out", audio=tone(0.02)))
            await a._on_event(LiveEvent("tool_call", name="find", call_id="f"))
            await a._tool_tasks["f"]
            assert not a._answered["f"]["ok"]
            a.tool_find.assert_not_awaited()
            s.emit_media.assert_not_awaited()
            if end == "spoken":
                await a._on_event(LiveEvent("transcript_in", text="停止", final=True))
            elif end == "close":
                await s.live_stop()
            else:
                s.resolve(prompt["confirm_id"], end == "approve")
                if end == "approve":
                    cmd = (await next_of(sent, "computer.commands"))["cmds"][0]
                    s.resolve(cmd["cmd_id"], {"ok": True, "at": 10, "observed": {"via": "pid-events"}})
            await asyncio.gather(*a.tasks, return_exceptions=True)
            assert not a._ready(push(11, 9)) and frames.empty()
            fresh = push(12, 12)
            if end in ("spoken", "close"):
                assert not a._ready(fresh) and a.frame_task.done()
            else:
                assert await frames.get() == (fresh.seq, "")
                assert len(a.loops) == 3 and not a._turn_tools
        finally:
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 3))


@pytest.mark.parametrize("when", ["queued", "during", "in_reply", "same_batch"])
@pytest.mark.parametrize("approve", [True, False])
def test_a_live_answer_applies_only_to_the_displayed_command(monkeypatch, when, approve):
    from letitcook.safety.gate import SafetyGate, Verdict

    async def run():
        s, sent = live_confirm_session(monkeypatch)
        posted = []
        emit = s.emit

        async def assess(self, cmd, *args, **kwargs):
            return Verdict("confirm" if cmd.verb == "type" else "allow")

        async def record(kind, **data):
            if kind == "computer.commands":
                cmd = data["cmds"][0]
                posted.append(cmd["line"])
                s.resolve(cmd["cmd_id"], {"ok": True, "at": 1, "observed": {"via": "pid-events"}})
            else:
                await emit(kind, **data)

        monkeypatch.setattr(SafetyGate, "assess", assess)
        s.emit = record
        await s.live_start()
        a = s.live
        first, other = 'type "sample"', "press tab"

        async def act(cid, lines):
            await a._on_event(LiveEvent("tool_call", call_id=cid, name="act", args={"lines": lines}))

        try:
            await act("first", [first, other] if when == "same_batch" else [first])
            if when == "queued":
                await act("other", [other])
            ask = await next_of(sent, "confirm.request")
            if when == "during":
                await act("other", [other])
                await asyncio.sleep(0)
            s.resolve(ask["confirm_id"], approve)
            if when == "in_reply":
                await act("other", [other])
            await asyncio.gather(*a.tasks, return_exceptions=True)
            expected = [first] if approve else []
            assert posted == expected
            assert len(a.backend.results) == (1 if when == "same_batch" else 2)
            if when != "same_batch":
                assert a._answered["first"]["ok"] is approve and not a._answered["other"]["ok"]
                await act("other", [other])
                await asyncio.gather(*a.tasks)
                assert posted == expected
            else:
                assert not a._answered["first"]["ok"] and len(a._answered["first"]["done"]) == 1
            s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now()))
            await act("new", ["press right"])
            await asyncio.gather(*a.tasks)
            assert posted == [*expected, "press right"]
        finally:
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 3))


def test_a_denied_live_act_drops_the_acts_and_draws_queued_behind_it(monkeypatch):
    async def run():
        s, sent = live_confirm_session(monkeypatch)
        await s.live_start()
        try:
            async with asyncio.timeout(5):
                calls = [
                    ("a1", "act", ['type "pay now"']),
                    ("a2", "act", ["press return"]),
                    ("d1", "draw", ["box 1 1 20 20"]),
                ]
                for cid, name, lines in calls:
                    await s.live._on_event(LiveEvent("tool_call", call_id=cid, name=name, args={"lines": lines}))
                ask = await next_of(sent, "confirm.request")
                await s.receive(
                    json.dumps(dict(type="confirm.reply", data=dict(confirm_id=ask["confirm_id"], approved=False)))
                )
                await asyncio.gather(*s.live.tasks, return_exceptions=True)
                assert len(s.live.backend.results) == 3
                denied = s.live._answered["a1"]
                assert not denied["ok"] and "denied" in denied["error"]
                assert s.live._answered["a2"] == s.live._answered["d1"] == INTERRUPTED
                # Only the denied line was asked about, and nothing reached the app.
                assert all(k != "confirm.request" for k, _ in list(sent._queue))
                assert all(k != "computer.commands" for k, _ in list(sent._queue))
                assert not s.acting
                s.idle()
                # An act the model sends after the deny is asked about as usual.
                await s.live._on_event(
                    LiveEvent("tool_call", call_id="a3", name="act", args={"lines": ["press return"]})
                )
                await asyncio.sleep(0)
                assert not any(k == "confirm.request" for k, _ in list(sent._queue))
                assert not s.live._ready(s.ring.newest())  # pre-review frames cannot authorize new calls
                s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now()))
                again = await next_of(sent, "confirm.request")
                assert again["confirm_id"] != ask["confirm_id"]
                await s.stop()
            assert not s.acted
        finally:
            await s.close()

    asyncio.run(run())


def test_stop_does_not_wait_long_for_a_stalled_live_tool_reply(monkeypatch):
    """A cancelled Live tool lets go of the turn, then sends "stopped by the
    user"; a stalled provider socket must not hold stop for that send."""
    from letitcook.server import session as session_mod

    monkeypatch.setattr(session_mod, "LIVE_TOOL_STOP_WAIT_S", 0.2)

    async def run():
        s, sent = live_confirm_session(monkeypatch)
        await s.live_start()
        stalled = asyncio.Event()

        async def send_tool_result(call_id, name, result):
            stalled.set()
            await asyncio.Event().wait()  # the socket never drains

        s.live.backend.send_tool_result = send_tool_result
        try:
            async with asyncio.timeout(5):
                await s.live._on_event(
                    LiveEvent("tool_call", call_id="a1", name="act", args={"lines": ['type "pay now"']})
                )
                (act,) = s.live.tasks
                await next_of(sent, "confirm.request")
                loop = asyncio.get_running_loop()
                t0 = loop.time()
                await s.stop()
                assert loop.time() - t0 < 1.5
                # The reply is still stuck, but the turn is free.
                await stalled.wait()
                assert not act.done() and not s.acting and not s.stopping
                s.idle()
        finally:
            await s.close()

    asyncio.run(run())


def test_stop_never_leaves_the_session_busy_when_its_caller_is_cancelled():
    async def run():
        s, _ = local_session()
        s.job = asyncio.create_task(asyncio.Event().wait())
        stopper = asyncio.create_task(s.stop(False))
        await asyncio.sleep(0)
        stopper.cancel()
        await asyncio.gather(stopper, return_exceptions=True)
        assert not s.stopping
        await asyncio.gather(s.job, return_exceptions=True)
        s.idle()
        await s.close()

    asyncio.run(run())


def test_make_backend_specs():
    cfg = Config()
    assert make_backend("fake:fixture", cfg).name == "fake:fixture"
    try:
        make_backend("nope:x", cfg)
    except ValueError as exc:
        assert "unknown live provider" in str(exc)
    else:
        raise AssertionError


def test_gemini_assembles_the_full_utterance_before_classifying_a_stop():
    b = GeminiLiveBackend(api_key="k")
    b.session = StubGeminiSession(
        [
            {"serverContent": {"inputTranscription": {"text": text, "finished": final}}}
            for text, final in [
                ("停", False),
                ("止", True),
                ("stop", False),
                ("", True),
                ("", True),  # replayed end marker must not erase the preceding sentence
                ("don't ", False),
                ("stop", True),
                ("请", False),
                ("请停止", True),
            ]
        ]
    )

    async def run():
        return [e.text async for e in b.events() if e.kind == "transcript_in" and e.final]

    assert asyncio.run(run()) == ["停止", "stop", "don't stop", "请停止"]


@pytest.mark.parametrize("vad", [False, True])
@pytest.mark.parametrize(
    ("prefix", "last", "ok"),
    [
        ("", "请停止", False),
        ("停", "止", False),
        ("不要", "打开日历", False),
        ("Press Tab", ", actually no", False),
        ("[BLANK_AUDIO]", "", False),
        ("Press ", "Tab", True),
        ("按", "按下回车", True),
    ],
)
def test_gemini_holds_a_call_until_the_request_is_complete(vad, prefix, last, ok):
    async def run():
        backend = GeminiLiveBackend(api_key="fixture")
        backend.send_tool_result = AsyncMock()
        packets = [{"voiceActivity": {"type": "ACTIVITY_START"}}] if vad else []
        if prefix or not vad:
            packets.append({"serverContent": {"inputTranscription": {"text": prefix, "finished": False}}})
        if vad:
            packets.append({"voiceActivity": {"type": "ACTIVITY_END"}})
        call = {"toolCall": {"functionCalls": [{"id": "a", "name": "act"}]}}
        backend.session = StubGeminiSession(
            [*packets, call, {"serverContent": {"inputTranscription": {"text": last, "finished": True}}}, call]
        )
        backend.close = AsyncMock()
        s, _ = local_session()
        s.emit = AsyncMock()
        s.live = a = LiveAgent(s, backend, None, None)
        a.tool_act = AsyncMock(return_value={"ok": True})
        try:
            async for ev in backend.events():
                await a._on_event(ev)
                await asyncio.sleep(0)
                if ev.kind == "tool_call" and not a.repeated_calls:
                    a.tool_act.assert_not_awaited()
                if ev.kind == "transcript_in" and ev.final:
                    await asyncio.gather(*a.tasks, return_exceptions=True)
            await asyncio.gather(*a.tasks, return_exceptions=True)
            assert a.tool_act.await_count == int(ok) and a._answered["a"]["ok"] is ok
        finally:
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 2))


@pytest.mark.parametrize(
    ("first", "last", "blocked"),
    [
        ("Do not type ", "a" * 500, True),
        ("Don't" + " " * 500, "stop", False),
        ("Type ", "a" * 500, False),
        ("a" * 70_000, "Press Tab", True),
        ("", "a" * 70_000, True),
    ],
)
def test_gemini_caption_length_does_not_decide_what_to_run(first, last, blocked):
    async def run():
        b = GeminiLiveBackend(api_key="fixture")
        b.session = StubGeminiSession(
            [
                {"serverContent": {"inputTranscription": {"text": first}}},
                {"serverContent": {"inputTranscription": {"text": last, "finished": True}}},
            ]
        )
        s, _ = local_session()
        s.emit, s.stop = AsyncMock(), AsyncMock()
        a = LiveAgent(s, b, None, None)
        async for ev in b.events():
            await a._on_event(ev)
        assert a.restate is blocked
        s.stop.assert_not_awaited()
        assert all(len(c.kwargs["text"]) <= 400 for c in s.emit.await_args_list)
        await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("words_first", [True, False])
@pytest.mark.parametrize(
    ("last", "expected"),
    [
        ({"text": "Tab", "endOffset": "1.500s"}, ["Press Tab"]),
        ({"text": "Tab", "end_offset": "1.5s"}, ["Press Tab"]),
        ({"text": "Tab", "endOffset": "1.500s", "finished": False}, []),
        ({"text": "Tab", "endOffset": "1.490s"}, []),
        ({"text": "Tab"}, []),
        ({"text": "Tab", "finished": True}, ["Press Tab"]),
    ],
)
def test_gemini_can_match_the_audio_boundary_in_either_order(words_first, last, expected):
    async def run():
        def words(**kw):
            return {"serverContent": {"inputTranscription": kw}}

        end = {"voice_activity": {"type": "ACTIVITY_END", "audio_offset": "1.500s"}}
        b = GeminiLiveBackend(api_key="fixture")
        b.session = StubGeminiSession(
            [
                {"voiceActivity": {"type": "ACTIVITY_START", "audioOffset": "1s"}},
                words(text="Press ", endOffset="1.200s"),
                words(text="old", endOffset="0.9s", finished=True),
                {"serverContent": {"turnComplete": True}},
                *([words(**last), end] if words_first else [end, words(**last)]),
            ]
        )
        return [e.text async for e in b.events() if e.kind == "transcript_in" and e.final]

    assert asyncio.run(run()) == expected


@pytest.mark.parametrize(
    ("first", "last", "stop"),
    [("Wait, ", "stop", True), ("等等，停", "止", True), ("don't ", "stop", False), ("输入", "停止", False)],
)
def test_gemini_stop_uses_the_final_sentence_across_a_reply_boundary(first, last, stop):
    async def run():
        b = GeminiLiveBackend(api_key="k")
        b.session = StubGeminiSession(
            [
                {"serverContent": {"inputTranscription": {"text": first}}},
                {"serverContent": {"turnComplete": True}},
                {"serverContent": {"inputTranscription": {"text": last}}},
                {"serverContent": {"inputTranscription": {"finished": True}}},
            ]
        )
        s, _ = local_session()
        s.stop, s.emit = AsyncMock(), AsyncMock()
        agent = LiveAgent(s, FakeLiveBackend(), None, None)
        async for event in b.events():
            if event.kind == "transcript_in" and not event.final:
                s.stop.assert_not_awaited()
            await agent._on_event(event)
        assert s.stop.await_count == int(stop)
        assert s.emit.await_args.kwargs == dict(role="user", text=first + last, final=True)
        await s.close()

    asyncio.run(run())


def test_gemini_events_respects_interaction_status_and_tool_cancel():
    b = GeminiLiveBackend(api_key="k")
    b.session = StubGeminiSession(
        [
            {
                "serverContent": {
                    "outputTranscription": {"text": "Thinking..."},
                    "turnComplete": True,
                    "interactionStatus": "IN_PROGRESS",
                }
            },
            {"toolCallCancellation": {"ids": ["c99"]}},
            {
                "serverContent": {
                    "outputTranscription": {"text": "Done."},
                    "turnComplete": True,
                    "interactionStatus": "IDLE",
                }
            },
        ]
    )

    async def run():
        return [e async for e in b.events()]

    events = asyncio.run(run())
    kinds = [(e.kind, e.text, e.args) for e in events]
    assert kinds == [
        ("transcript_out", "Thinking...", {}),
        ("tool_cancel", "", {"ids": ["c99"]}),
        ("transcript_out", "Done.", {}),
        ("turn_complete", "", {}),
        ("error", "closed", {}),
        ("closed", "", {}),
    ]


@pytest.mark.parametrize(
    "end", [LiveEvent("activity", active=False), LiveEvent("transcript_in", text="next", final=True)]
)
def test_live_user_speaking_cuts_off_pending_text_and_audio(end):
    async def run():
        s, _ = local_session()
        agent = LiveAgent(s, FakeLiveBackend(), None, None, speak=True)
        s.emit = AsyncMock()
        s.emit_media = AsyncMock()
        try:
            for event in (
                LiveEvent("transcript_out", text="earlier"),
                LiveEvent("activity", active=True),
                LiveEvent("audio_out", audio=b"ab"),
                LiveEvent("transcript_out", text="cut short"),
                LiveEvent("turn_complete"),
                end,
                LiveEvent("transcript_out", text="next reply"),
                LiveEvent("audio_out", audio=b"cd"),
                LiveEvent("turn_complete"),
            ):
                await agent._on_event(event)
            s.emit_media.assert_awaited_once_with(3, b"cd")
            assert [c.kwargs["text"] for c in s.emit.await_args_list if c.kwargs.get("role") == "agent"] == [
                "earlier",
                "next reply",
                "next reply",
            ]
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("speak", [False, True])
@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "equal-size",
        "only-final",
        "same",
        "reasoning",
        "too-long",
        "old-app",
        "not-owner",
        "other-item",
        "wrong-output",
        "wrong-content",
        "mixed",
        "other-role",
        "ambiguous",
        "bad-body",
        "wrong-mode",
        "incomplete",
        "cancelled",
        "unidentified",
        "stopped",
        "review",
        "speech",
        "other-reply",
        "untagged",
        "bad-scalar",
        "bad-index",
        "different-end",
        "superseded",
    ],
)
def test_live_final_caption_is_scoped_to_the_streamed_assistant_message(case, speak):
    async def run():
        s, _ = local_session()
        s.owner = case != "not-owner"
        s.capabilities = {"live.delta"} if case == "old-app" else {"live.delta", "live.final"}
        s.emit = AsyncMock()
        b = OpenAIRealtimeBackend(api_key="fixture", speak=speak)
        a = LiveAgent(s, b, None, None, speak=speak)
        word = "transcript" if speak else "text"
        mode = "output_audio" if speak else "output_text"
        answer = "不要点这里 👩🏿‍💻" if case != "too-long" else "字" * 22000
        draft = {"same": answer, "only-final": "", "equal-size": "只要点这里 👩🏿‍💻"}.get(case, "要点这里 👩🏿‍💻")
        part = dict(type="wrong" if case == "wrong-mode" else mode, **{word: answer})
        msg = dict(
            type="message",
            role="user" if case == "other-role" else "assistant",
            status="completed",
            id="answer",
            content=[part],
        )
        output = dict(reasoning=[dict(type="reasoning"), msg], ambiguous=[msg, dict(msg, id="two")]).get(case, [msg])
        if case == "bad-body":
            msg["content"] = 7
        if case == "bad-scalar":
            part[word] = "\ud803"
        created = dict(type="response.created", response=dict(id="r"))
        delta = dict(
            type="response.output_audio_transcript.delta" if speak else "response.output_text.delta",
            response_id="r",
            item_id="other" if case == "other-item" else "answer",
            output_index=int(case in ("wrong-output", "reasoning")),
            content_index=int(case == "wrong-content"),
            delta=draft,
        )
        status = case if case in ("cancelled", "incomplete") else "completed"
        done = dict(
            type="response.done",
            response=dict(id=None if case == "unidentified" else "r", status=status, output=output),
        )
        packets = [created] + ([delta] if draft else [])
        if case == "bad-index":
            delta["output_index"] = False
        if case == "different-end":
            packets.append(dict(delta, type=delta["type"].removesuffix(".delta") + ".done", content_index=1))
        if case == "untagged":
            packets.append(dict(delta, response_id=None, delta="ghost"))
        if case == "superseded":
            packets[:0] = [dict(created, response={"id": "prior"}), dict(delta, response_id="prior", delta="stale")]
        if case == "mixed":
            packets.append(dict(delta, item_id="other", delta="!"))
            draft += "!"
        if case == "other-reply":
            packets.extend(
                [dict(delta, response_id="old", delta="ghost"), dict(done, response=dict(done["response"], id="old"))]
            )
        if case == "speech":
            packets.extend(
                [dict(type="input_audio_buffer.speech_started"), dict(type="input_audio_buffer.speech_stopped")]
            )
        packets.extend([done, dict(type="error", error=dict(code="end"))])
        b._ws = Mock(recv=AsyncMock(side_effect=map(json.dumps, packets)))
        try:
            async for ev in b.events():
                if ev.kind == "error":
                    break
                await a._on_event(ev)
                if ev.kind == "transcript_out":
                    if case == "review":
                        with a.review():
                            pass
                    if case == "stopped":
                        a.cancel_tools()
            rows = [m.kwargs for m in s.emit.await_args_list if m.args[0] == "live.transcript"]
            finals = [row for row in rows if row["final"]]
            if case in ("missing", "equal-size", "only-final", "reasoning", "other-reply", "untagged", "superseded"):
                if case == "superseded":
                    assert any(
                        c.args[0] == "live.activity" and c.kwargs.get("interrupted") for c in s.emit.await_args_list
                    )
                else:
                    assert [r["text"] for r in rows if not r["final"]] == ([draft] if draft else [])
                assert finals == [dict(role="agent", text=answer, final=True, offset=len(draft.encode()))]
            elif case == "too-long":
                assert finals == [dict(role="agent", text="", final=True, offset=65537)]
            elif case == "not-owner":
                assert finals == [dict(role="agent", text=draft, final=True)]
            else:
                assert all(not f["text"] for f in finals)
                if case in ("same", "old-app"):
                    assert len(finals) == 1 and finals[0]["offset"] == len(draft.encode())
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("interrupt", [True, False])
def test_late_cancelled_response_cannot_contaminate_a_new_reply(interrupt):
    async def run():
        backend = OpenAIRealtimeBackend(api_key="fixture")
        cancelled = {"type": "response.done", "response": {"id": "old", "status": "cancelled"}}
        packets = [
            {"type": "response.created", "response": {"id": "old"}},
            *(
                [{"type": "input_audio_buffer.speech_started"}, {"type": "input_audio_buffer.speech_stopped"}]
                if interrupt
                else [cancelled]
            ),
            {"type": "response.output_audio.delta", "response_id": "old", "delta": "YWI="},
            {"type": "response.created", "response": {"id": "new"}},
            {"type": "response.output_text.delta", "response_id": "new", "delta": "fresh"},
            cancelled,
            {"type": "response.output_audio.delta", "response_id": "old", "delta": "YWI="},
            {"type": "response.output_audio_transcript.delta", "response_id": "old", "delta": "stale"},
            {"type": "response.output_audio.delta", "response_id": "new", "delta": "Y2Q="},
            {"type": "response.done", "response": {"id": "new", "status": "completed"}},
        ]
        backend._ws = Mock(recv=AsyncMock(side_effect=map(json.dumps, packets)))
        events = backend.events()
        assert await anext(events) == LiveEvent("reply_started")
        if interrupt:
            assert await anext(events) == LiveEvent("activity", active=True)
            assert await anext(events) == LiveEvent("activity", active=False)
        else:
            assert await anext(events) == LiveEvent("interrupted")
            assert await anext(events) == LiveEvent("turn_complete")
        assert await anext(events) == LiveEvent("reply_started")
        assert await anext(events) == LiveEvent("transcript_out", text="fresh")
        assert await anext(events) == LiveEvent("audio_out", audio=b"cd")
        assert await anext(events) == LiveEvent("turn_complete")

    asyncio.run(run())


@pytest.mark.parametrize("provider", [OpenAIRealtimeBackend, QwenOmniBackend])
def test_realtime_interrupted_tool_answers_once_without_requesting_old_speech(provider):
    async def run():
        backend = provider(api_key="fixture")
        call = dict(call_id="old", name="act", arguments='{"lines":["press return"]}')
        if provider is OpenAIRealtimeBackend:
            call = {"item": dict(call, type="function_call", status="completed")}
        packets = [
            {"type": "input_audio_buffer.speech_started", "item_id": "speaking"},
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "item_id": "earlier",
                "transcript": "Click",
            },
            {"type": "input_audio_buffer.speech_stopped", "item_id": "earlier"},
            dict(call, type=backend.function_call_event),
            {"type": "input_audio_buffer.speech_stopped", "item_id": "speaking"},
        ]
        backend._ws = Mock(recv=AsyncMock(side_effect=map(json.dumps, packets)), send=AsyncMock())
        s, _ = local_session()
        s.emit = AsyncMock()
        a = LiveAgent(s, backend, None, None)
        a.tool_act = AsyncMock(return_value={"ok": True})
        events = backend.events()
        for kind in ("activity", "tool_call", "activity"):
            event = await anext(events)
            assert event.kind == kind
            await a._on_event(event)
        await asyncio.gather(*a.tasks)
        a.tool_act.assert_not_awaited()
        await a._on_event(LiveEvent("tool_call", name="act", call_id="new"))
        await asyncio.sleep(0)
        a.tool_act.assert_not_awaited()
        await a._on_event(LiveEvent("transcript_in", text="press tab", final=True))
        await asyncio.gather(*a.tasks)
        a.tool_act.assert_awaited_once()
        ack, new, response = [json.loads(c.args[0]) for c in backend._ws.send.await_args_list]
        assert ack["item"]["call_id"] == "old" and json.loads(ack["item"]["output"])["interrupted"]
        assert new["item"]["call_id"] == "new" and response == {"type": "response.create"}
        await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("outcome", ["stop", "请停止", "不要打开日历", "[BLANK_AUDIO]", "", None, "press tab"])
@pytest.mark.parametrize("after", ["end", "waiting"])
def test_realtime_waits_for_the_matching_transcript_before_input(outcome, after):
    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        backend = OpenAIRealtimeBackend(api_key="fixture")
        kind = "conversation.item.input_audio_transcription."
        call = dict(
            type="function_call", status="completed", name="act", arguments='{"lines":["press tab"]}', call_id="a"
        )
        packets = [
            dict(type="input_audio_buffer.speech_started", item_id="u"),
            dict(type="input_audio_buffer.speech_stopped", item_id="u"),
            dict(type=kind + "completed", item_id="old", transcript="press tab"),
            dict(type=kind + "completed", transcript="press tab"),
            dict(type=backend.function_call_event, item=call),
            dict(type=kind + ("failed" if outcome is None else "completed"), item_id="u", transcript=outcome),
        ]
        backend._ws = Mock(recv=AsyncMock(side_effect=map(json.dumps, packets)), send=AsyncMock())
        s.live = a = LiveAgent(s, backend, None, None)
        a.tool_act = AsyncMock(return_value={"ok": True})
        events = backend.events()
        try:
            while True:
                e = await anext(events)
                await a._on_event(e)
                if e.kind == "tool_call":
                    break
            if after == "waiting":
                await asyncio.sleep(0)
            a.tool_act.assert_not_awaited()
            await a._on_event(await anext(events))
            await asyncio.gather(*a.tasks, return_exceptions=True)
            assert a.tool_act.await_count == int(outcome == "press tab")
            if outcome == "press tab":
                assert a._answered["a"]["ok"]
            else:
                assert not a._answered["a"]["ok"]
                assert not any(
                    json.loads(c.args[0])["type"] == "response.create" for c in backend._ws.send.await_args_list
                )
                await a._on_event(LiveEvent("tool_call", call_id="b", name="act"))
                await asyncio.gather(*a.tasks)
                a.tool_act.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 3))


@pytest.mark.parametrize(
    "provider,case",
    [(OpenAIRealtimeBackend, "disabled")]
    + [
        (provider, case)
        for provider in (OpenAIRealtimeBackend, GeminiLiveBackend)
        for case in ("timeout", "speak", "status", "stop", "first", "unprompted", "window", "app")
    ],
)
def test_realtime_never_reuses_a_delayed_action_for_a_different_request(monkeypatch, provider, case):
    from letitcook.live import agent

    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        backend = provider(api_key="fixture", **({"transcribe": None} if case == "disabled" else {}))
        backend.send_tool_result = AsyncMock()
        s.live = a = LiveAgent(s, backend, None, None)
        a.tool_act = AsyncMock(return_value={"ok": True})
        if case in ("timeout", "unprompted"):
            monkeypatch.setattr(agent, "TRANSCRIPT_WAIT_S", 0.001)

        async def speech():
            for active in (True, False):
                await a._on_event(LiveEvent("activity", active=active))

        words = LiveEvent("transcript_in", text="Press Tab", final=True)
        try:
            if case != "unprompted":
                await speech()
            if case == "first":
                await a._on_event(words)
            await a._on_event(LiveEvent("tool_call", call_id="pending", name="act"))
            if case == "window":  # changed before the call's task even starts
                s.ring.newest().meta["window_revision"] = 2
            await asyncio.sleep(0)
            if case in ("disabled", "first"):
                a.tool_act.assert_awaited_once()
                return
            a.tool_act.assert_not_awaited()
            if case in ("timeout", "unprompted"):
                await asyncio.gather(*a.tasks)
                assert not a._answered["pending"]["ok"]
                errors = [c.kwargs for c in s.emit.await_args_list if c.args[0] == "error"]
                assert len(errors) == int(case == "timeout")
            if case in ("status", "stop"):
                await a._on_event(LiveEvent("tool_call", call_id="control", name="task", args={"op": case}))
                await a._tool_tasks["control"]
                assert a._answered["control"]["ok"]
            if case == "speak":
                await speech()
            if case == "app":
                s.state["frontmost_app"] = "Calendar"
            await a._on_event(words)
            await asyncio.gather(*a.tasks, return_exceptions=True)
            assert a.tool_act.await_count == int(case == "status")
            await a._on_event(LiveEvent("tool_call", call_id="pending", name="act"))
            await asyncio.gather(*a.tasks)
            assert a.tool_act.await_count == int(case == "status")
            if case in ("timeout", "window", "app"):
                await a._on_event(LiveEvent("tool_call", call_id="retry", name="act"))
                await asyncio.gather(*a.tasks)
                a.tool_act.assert_not_awaited()
                await speech()
                await a._on_event(words)
                await a._on_event(LiveEvent("tool_call", call_id="fresh", name="act"))
                await asyncio.gather(*a.tasks)
                a.tool_act.assert_awaited_once()
        finally:
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 1))


@pytest.mark.parametrize("first", ["completed", "failed"])
def test_realtime_ignores_a_second_final_for_the_same_speech(first):
    async def run():
        backend = OpenAIRealtimeBackend(api_key="fixture")
        kind = "conversation.item.input_audio_transcription."
        packets = [
            dict(type="input_audio_buffer.speech_started", item_id="u"),
            dict(type=kind + first, item_id="u", transcript="stop"),
            dict(type=kind + "completed", item_id="u", transcript="press return"),
            dict(type=kind + "delta", item_id="u", delta="late"),
            dict(type="input_audio_buffer.speech_started", item_id="next"),
            dict(type=kind + "completed", item_id="next", transcript="hello"),
        ]
        backend._ws = Mock(recv=AsyncMock(side_effect=map(json.dumps, packets)))
        events = backend.events()
        for expected in ("stop" if first == "completed" else "", "hello"):
            assert await anext(events) == LiveEvent("activity", active=True)
            assert await anext(events) == LiveEvent("transcript_in", final=True, text=expected)

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["input_audio_buffer.speech_started", "response.done"])
def test_barge_in_while_sending_a_receipt_never_restarts_that_response(kind):
    async def run():
        backend = OpenAIRealtimeBackend(api_key="fixture")
        pending, finish = asyncio.Event(), asyncio.Event()

        async def send(message):
            pending.set()
            await finish.wait()

        packet = json.dumps({"type": kind, "response": {"status": "cancelled"}})
        backend._ws = Mock(recv=AsyncMock(return_value=packet), send=AsyncMock(side_effect=send))
        receipt = asyncio.create_task(backend.send_tool_result("old", "act", {"ok": True}))
        await pending.wait()
        assert (await anext(backend.events())).kind in ("activity", "interrupted")
        finish.set()
        await receipt
        backend._ws.send.assert_awaited_once()
        assert json.loads(backend._ws.send.await_args.args[0])["item"]["call_id"] == "old"

    asyncio.run(run())


@pytest.mark.parametrize("mixed", ["interrupted", "activity", "correction"])
@pytest.mark.parametrize("alternate", [False, True])
def test_gemini_interruption_precedes_tools_and_partial_transcripts_in_the_same_message(mixed, alternate):
    async def run():
        b = GeminiLiveBackend(api_key="fixture")
        call = {"id": "stale", "name": "act", "args": {"lines": ["press return"]}}
        msg = {"toolCall": {"functionCalls": [call]}}
        if mixed == "activity":
            msg["voice_activity" if alternate else "voiceActivity"] = {"type": "ACTIVITY_START"}
        text = "不要打开日历" if mixed == "correction" else "please"
        msg["server_content" if alternate else "serverContent"] = {
            "interrupted": mixed == "interrupted",
            "input_transcription" if alternate else "inputTranscription": {"text": text, "finished": True},
        }
        b.session = StubGeminiSession(
            [
                msg,
                {"serverContent": {"inputTranscription": {"text": "Press Tab", "finished": True}}},
                {"toolCall": {"functionCalls": [call, dict(call, id="next", args={"lines": ["press tab"]})]}},
            ]
        )
        s, _ = local_session()
        s.emit = AsyncMock()
        a = LiveAgent(s, FakeLiveBackend(), None, None)
        a.tool_act = AsyncMock(return_value={"ok": True})
        async for event in b.events():
            await a._on_event(event)
            await asyncio.sleep(0)  # Any emit can yield, including the input transcript.
        await asyncio.gather(*a.tasks, return_exceptions=True)
        a.tool_act.assert_awaited_once_with(lines=["press tab"])
        await s.close()

    asyncio.run(run())


def test_gemini_interrupted_message_cannot_restart_playback():
    # Gemini can put the tail of the cut-off reply on the same message as
    # interrupted. Both the words and samples belong to the old reply.
    b = GeminiLiveBackend(api_key="k")
    b.session = StubGeminiSession(
        [
            {"serverContent": {"outputTranscription": {"text": "I was going to "}}},
            {
                "serverContent": {
                    "interrupted": True,
                    "modelTurn": {
                        "parts": [{"text": "click the "}, {"inlineData": {"data": base64.b64encode(b"ab").decode()}}]
                    },
                    "outputTranscription": {"text": "Send button"},
                }
            },
            {"serverContent": {"outputTranscription": {"text": "Okay, I stopped."}}},
            {"serverContent": {"turnComplete": True}},
        ]
    )

    async def run():
        backend_events = [e async for e in b.events()]
        s = Session(Config(provider="fake:scripted", decider="local", grounder=""), ws=AsyncMock())
        agent = LiveAgent(s, FakeLiveBackend(), None, None)
        agent.trace = []
        try:
            for e in backend_events:
                if e.kind in ("transcript_out", "interrupted", "turn_complete"):
                    await agent._on_event(e)
        finally:
            await s.close()
        return backend_events, agent

    events, agent = asyncio.run(run())
    assert [(e.kind, e.text) for e in events if e.kind != "audio_out"] == [
        ("transcript_out", "I was going to "),
        ("interrupted", ""),
        ("transcript_out", "Okay, I stopped."),
        ("turn_complete", ""),
        ("error", "closed"),
        ("closed", ""),
    ]
    assert not any(e.kind == "audio_out" for e in events)
    assert [entry["agent"] for entry in agent.trace if "agent" in entry] == ["Okay, I stopped."]


def test_gemini_backend_resamples_audio_to_16khz():
    b = GeminiLiveBackend(api_key="k")
    b.session = AsyncMock()
    pcm_24k = tone(0.1, rate=24000)
    asyncio.run(b.send_audio(pcm_24k, 24000))
    sent_pcm = b.session.send_audio.await_args.args[0]
    sent_rate = b.session.send_audio.await_args.kwargs["sample_rate"]
    assert sent_rate == 16000
    assert abs(len(sent_pcm) // 2 - 1600) <= 1


def test_live_agent_cancels_inflight_tool_on_tool_cancel():
    from letitcook.live.agent import LiveAgent

    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow_act(lines=()):
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def run():
        s, _ = local_session()
        await s.live_start()
        agent: LiveAgent = s.live
        agent.tool_act = slow_act  # type: ignore[method-assign]
        agent.backend.send_tool_result = AsyncMock()  # type: ignore[method-assign]
        await agent._on_event(LiveEvent("tool_call", call_id="c1", name="act", args={"lines": ["wait 100"]}))
        await asyncio.wait_for(started.wait(), 1)
        await agent._on_event(LiveEvent("tool_cancel", args={"ids": ["c1"]}))
        await asyncio.wait_for(cancelled.wait(), 1)
        await asyncio.sleep(0)
        assert agent.backend.send_tool_result.await_count == 0
        await s.live_stop()

    asyncio.run(run())


@pytest.mark.parametrize("speak", [True, False, "yes"])
def test_realtime_output_modality_matches_the_explicit_mac_setting(monkeypatch, speak):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic")
    monkeypatch.setattr(OpenAIRealtimeBackend, "connect", AsyncMock())

    async def run():
        s, _ = local_session()
        s.owner = True
        try:
            await s.receive(
                json.dumps({"type": "live.start", "data": {"provider": "openai-realtime:fixture", "speak": speak}})
            )
            assert s.live.backend.session_update("", [])["session"]["output_modalities"] == (
                ["audio"] if speak is True else ["text"]
            )
        finally:
            await s.close()

    asyncio.run(run())


def test_live_start_and_cleanup_have_deadlines_and_do_not_switch_models(monkeypatch):
    monkeypatch.setattr("letitcook.server.session.LIVE_CONNECT_S", 0.02)
    monkeypatch.setattr("letitcook.live.agent.LIVE_CLOSE_S", 0.02)

    async def stall(*args):
        await asyncio.Event().wait()

    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        try:
            with monkeypatch.context() as m:
                connect, close = AsyncMock(side_effect=stall), AsyncMock(side_effect=stall)
                m.setattr(FakeLiveBackend, "connect", connect)
                m.setattr(FakeLiveBackend, "close", close)
                with pytest.raises(ValueError, match="timed out"):
                    await s.live_start()
                connect.assert_awaited_once()
                close.assert_awaited_once()
                assert s.live is None and s._opening is None and not s.emit.await_args.kwargs["on"]
            await s.live_start()
            assert s.live
        finally:
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 2))


def test_live_missing_key_keeps_session_available_for_retry(monkeypatch, capsys):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    async def run():
        s, _ = local_session()
        s.owner = True  # the app that started the brain names the user's Live choice
        s.emit = AsyncMock()
        try:
            spec = "gemini-live:gemini-4-live"
            await s.receive(json.dumps({"type": "live.start", "data": {"provider": spec}}))
            assert s.live is None
            event = s.emit.await_args
            assert event.args == ("live.state",) and event.kwargs["on"] is False
            assert event.kwargs["provider"] == spec
            assert "GEMINI_API_KEY" in event.kwargs["error"]
            await s.receive(json.dumps({"type": "live.start", "data": {}}))
            assert s.live is not None
        finally:
            await s.close()

    asyncio.run(run())
    assert "GEMINI_API_KEY" in capsys.readouterr().err


def test_live_connection_failure_closes_backend_and_redacts_error(monkeypatch, capsys):
    secret = "synthetic-proxy-token"
    monkeypatch.setenv("TEST_PROXY_TOKEN", secret)
    connect = AsyncMock(
        side_effect=ImportError(f"python-socks required for socks5://user:proxy-pass@localhost\n{secret}")
    )
    close = AsyncMock(side_effect=RuntimeError("cleanup failed"))
    monkeypatch.setattr(FakeLiveBackend, "connect", connect)
    monkeypatch.setattr(FakeLiveBackend, "close", close)

    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        try:
            await s.receive(json.dumps({"type": "live.start", "data": {}}))
            close.assert_awaited_once()
            assert s.live is None
            error = s.emit.await_args.kwargs["error"]
            assert "python-socks" in error and secret not in error and "proxy-pass" not in error
        finally:
            await s.close()

    asyncio.run(run())
    log = capsys.readouterr().err
    assert "python-socks" in log and secret not in log and "proxy-pass" not in log


@pytest.mark.parametrize("password", ["ab/Pr0xyS3cretPw", "ab@Pr0xyS3cretPw", "ab/c@Pr0xy:S3cret"])
def test_live_start_error_hides_proxy_passwords_with_slash_or_at(monkeypatch, capsys, password):
    # A password stops neither at "/" nor at "@". It is also scrubbed where an
    # error quotes it outside the URL, because the proxy setting names it.
    from urllib.parse import quote

    monkeypatch.setenv("SOCKS_PROXY", f"socks5://user:{quote(password, safe='')}@127.0.0.1:9")
    url = f"socks5://user:{password}@127.0.0.1:9"
    error = ValueError(f"InvalidProxy: {url} (password {password} rejected)")
    monkeypatch.setattr(FakeLiveBackend, "connect", AsyncMock(side_effect=error))

    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        try:
            await s.receive(json.dumps({"type": "live.start", "data": {}}))
            assert s.live is None
            return s.emit.await_args.kwargs["error"]
        finally:
            await s.close()

    shown = asyncio.run(run())
    log = capsys.readouterr().err
    for text in (shown, log):
        assert "InvalidProxy" in text and "127.0.0.1:9" in text
        assert "Pr0xy" not in text and "S3cret" not in text, text
