"""A synthetic Mac points at a small control. No screen capture, input, microphone or credentials."""

import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import Mock

import pytest

from letitcook import instant
from letitcook.providers.base import ProviderError
from letitcook.providers.fake import FakeProvider
from letitcook.providers.gemini import GeminiProvider
from letitcook.providers.gemini_computer_use import GeminiComputerUseProvider
from test_routines import BUTTON, FIELD, app

POINT = dict(x=-450.25, y=-30.25)
META = dict(display=7, scale=2, region=[-500, -40, 64, 48], windows=1, window_revision=8)
PROOF = {"pixel": [99, 19], "region": [81, 4, 45, 30]}
PRIVATE = dict(FIELD, value="UNRELATED FIELD")
ICON = dict(BUTTON, help="Find matching documents")
REPLY = 'press tab\nclick 1 2\ndone "a caption"'
NAMES = (
    "What is this?",
    "What's this icon?",
    "What am I pointing at?",
    "What is under the cursor?",
    "这是什么？",
    "這是什麼？",
    "这个按钮叫什么？",
    "光标指着什么？",
)
HELP = (
    "What does this do?",
    "What does this button do?",
    "Explain this icon.",
    "What is this for?",
    "这个按钮有什么用？",
    "這個按鈕是做什麼的？",
    "请解释一下这个图标",
    "这是干嘛的？",
)


@asynccontextmanager
async def fixture(tmp_path, monkeypatch, *, mode="guide", button=ICON):
    async with app(tmp_path, monkeypatch, mode=mode) as c:
        s = c.session
        s.owner = True
        s.capabilities.update(("point.window", "point.read"))
        s.memory = "private preference"
        s._has_frame_meta = True
        c.frame(PRIVATE, *([button] if button else []))
        s.ring.newest().meta.update(META)
        c.proof = lambda q: PROOF
        c.emitted = []
        c.respond = None
        c.ready = asyncio.Event()
        send = c.send

        async def wire(raw):
            await send(raw)
            event = json.loads(raw)
            if event["type"] == "point.check":
                q = event["data"]
                answer = c.proof(q)
                if answer is not None:
                    await s.receive(json.dumps(dict(type="point.result", data=dict(query_id=q["query_id"], **answer))))

        c.send = wire

        class Reader(FakeProvider):
            async def stream_text(self, messages, **options):
                c.emitted.append((messages, options))
                c.ready.set()
                if c.respond:
                    await c.respond()
                yield REPLY

        monkeypatch.setattr(
            "letitcook.server.session.get_provider", lambda *_: Reader(script='press tab\ndone "bad"\n')
        )
        monkeypatch.setattr("letitcook.server.session.get_decider", Mock(side_effect=AssertionError))
        yield c
        assert not c.commands and not c.data("ax.query") and not s.pending and not s.history
        assert "routine" not in c.data("task.updated")[-1]
        assert "UNRELATED FIELD" not in s.telemetry.path.read_text()


async def speak(c, text, point=POINT):
    s = c.session
    s.cfg.stt = "fake:" + text
    await s.listen(b"\x00\x10\x00\xf0" * 36000, point=point, request_id="evt_pt")
    if s.job:
        await s.job
    return c.data("task.updated")[-1]


@pytest.mark.parametrize("text", NAMES + HELP)
@pytest.mark.parametrize("mode", ("guide", "background"))
def test_for_one_exact_control_the_mac_only_checks_the_point(tmp_path, monkeypatch, mode, text):
    async def run():
        async with fixture(tmp_path, monkeypatch, mode=mode) as c:
            c.session.cfg.provider = "openai:unused"
            c.session.require_key = Mock(side_effect=AssertionError)
            monkeypatch.setattr("letitcook.server.session.get_provider", Mock(side_effect=AssertionError))
            result = await speak(c, text)
            assert result["outcome"] == "completed" and not c.emitted
            assert c.data("say") == [{"text": ICON["title" if text in NAMES else "help"]}]
            (check,) = c.data("point.check")
            assert check["point_id"] == "evt_pt" and check["frame_seq"] == 2 and check["final"]

    asyncio.run(run())


@pytest.mark.parametrize("case", ("missing", "button", "heartbeat", "screen", "edge", "replay", "reactivate"))
def test_crop_replaces_the_table_and_full_image_even_for_command_like_replies(tmp_path, monkeypatch, case):
    async def run():
        async with fixture(tmp_path, monkeypatch, button=BUTTON if case == "button" else None) as c:
            s = c.session
            point = POINT
            if case == "screen":
                s.capture_mode = "screen"
                s.target_app = None
                s.displays = {7: dict(origin=[-500, -40], width_pt=64, height_pt=48)}
                for k in ("region", "windows", "window_revision"):
                    del s.ring.newest().meta[k]
            if case == "edge":
                point = dict(x=-436.1, y=7.9)
                c.proof = lambda q: dict(pixel=[127, 95], region=[96, 72, 32, 24])
            if case == "heartbeat":

                async def repeat():
                    c.frame(PRIVATE)
                    s.ring.newest().meta.update(META)

                c.respond = repeat
            result = await speak(c, HELP[0], point)
            assert result["outcome"] == "completed"
            ((messages, opts),) = c.emitted
            (image,) = opts["images"]
            assert not opts["tools"] and not image.meta
            assert (image.width, image.height) == ((128, 96) if case == "edge" else (180, 120))
            assert image.jpeg != s.ring.newest().jpeg
            assert HELP[0] == messages[1].content
            assert all(v not in str(messages) for v in ("private preference", "FixtureApp", "UNRELATED", "AXButton"))
            assert [q["final"] for q in c.data("point.check")] == [False, True]
            assert c.data("say") == [{"text": REPLY}]
            if case in ("replay", "reactivate"):
                if case == "replay":
                    await c.ask(HELP[0], replay=True)
                else:
                    await c.receive("task.activate", task_id=result["task_id"])
                    await s.job
                assert c.data("task.updated")[-1]["state"] == "stopped"
                assert len(c.emitted) == len(c.data("say")) == 1

    asyncio.run(run())


@pytest.mark.parametrize(
    "case",
    (
        "lost",
        "old",
        "invalid",
        "absent",
        "paused",
        "wrong",
        "full",
        "negative",
        "outside",
        "bool",
        "float",
        "large",
        "empty",
        "timeout",
        "sensitive",
        "editable",
        "secure",
        "foreign",
        "late-control",
        "early-control",
        "layer",
        "overlap",
        "inexact",
        "partial",
        "truncated",
        "dialog",
        "other-window",
        "new-display",
        "revision",
        "changed",
        "late-window",
        "late-pixels",
        "late-hold",
        "late-invalid",
    ),
)
def test_bad_point_or_unsafe_content_does_not_escalate_or_claim_success(tmp_path, monkeypatch, case):
    async def run():
        async with fixture(tmp_path, monkeypatch, button=None) as c:
            s = c.session
            frame = s.ring.newest()
            damaged = {
                "sensitive": dict(title="Password"),
                "editable": dict(role="AXTextField", value="private"),
                "secure": dict(role="AXSecureTextField"),
                "foreign": dict(role="UnknownControl"),
                "layer": dict(layer="sheet"),
                "inexact": dict(inexact=True),
                "partial": dict(x=98, w=32),
                "dialog": dict(dialog="Are you sure?"),
                "overlap": {},
                "truncated": {},
            }
            if case in damaged:
                c.frame(dict(ICON, **damaged[case]), *([dict(ICON, n=3)] if case == "overlap" else []))
                s.ring.newest().meta.update(META)
                s.elements.latest.truncated = case == "truncated"
            if case == "old":
                frame.t -= 4
            if case == "absent":
                s.ring = type(s.ring)()
            if case == "paused":
                s.note_frames_held("paused")
            if case == "invalid":
                frame.meta["region"] = [0, 0, 1, 0]

            def proof(q):
                if case == "early-control":
                    c.frame(dict(ICON, title="Password"))
                    s.ring.newest().meta.update(META)
                if case in ("other-window", "late-invalid") and q["final"] == case.startswith("late"):
                    return {}
                if case == "timeout":
                    return None
                if case in ("revision", "new-display", "changed"):
                    c.frame(PRIVATE, color="blue" if case == "changed" else "white")
                    s.ring.newest().meta.update(
                        META, window_revision=9 if case == "revision" else 8, display=8 if case == "new-display" else 7
                    )
                if case == "wrong":
                    return dict(PROOF, pixel=[98, 19])
                return dict(
                    PROOF,
                    region={
                        "full": [0, 0, 128, 96],
                        "outside": [24, 4, 20, 20],
                        "negative": [-1, 2, 120, 28],
                        "large": [88, 4, 70, 42],
                        "empty": [99, 19, 0, 0],
                        "bool": [True, 4, 45, 30],
                        "float": [81, 4, 45.0, 30],
                    }.get(case, PROOF["region"]),
                )

            async def late():
                if case == "late-control":
                    c.frame(dict(ICON, title="Password"))
                    s.ring.newest().meta.update(META)
                if case == "late-hold":
                    s.note_frames_held("paused")
                if case in ("late-window", "late-pixels"):
                    c.frame(PRIVATE, color="blue" if case == "late-pixels" else "white")
                    s.ring.newest().meta.update(META, window_revision=9 if case == "late-window" else 8)

            c.proof = proof
            c.respond = late
            result = await speak(c, HELP[0], None if case == "lost" else POINT)
            assert result["state"] == "stopped" and not c.data("say")
            assert len(c.emitted) == int(case.startswith("late"))

    asyncio.run(run())


@pytest.mark.parametrize(
    "text",
    (
        "What is HTTP?",
        "What is in this window?",
        "Read the Search label",
        "点这里",
        "这个有什么用，然后点击",
        "Click this icon",
        "What is this and click it",
        "What did I just select?",
        "解释这个文件",
        "这个网页的内容是什么？",
        "Type 'What is this?'",
        "No screenshots, what is this?",
    ),
)
def test_point_read_never_replaces_a_different_task(text):
    assert not instant.point_question(text)


@pytest.mark.parametrize("provider", (GeminiProvider, GeminiComputerUseProvider))
def test_a_rejected_model_request_never_resends_the_image(tmp_path, monkeypatch, provider):
    async def run():
        async with fixture(tmp_path, monkeypatch, button=None) as c:
            bodies = []

            async def events(url, *, payload, **kwargs):
                bodies.append(payload)
                if len(bodies) == 1:
                    raise ProviderError("unsupported setting", status=400)
                yield {"candidates": [{"content": {"parts": [{"text": "unwanted second answer"}]}}]}

            monkeypatch.setattr("letitcook.providers.gemini.sse_json", events)
            model = provider("gemini-2.5-flash", "stub", "https://local.invalid")
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: model)
            result = await speak(c, HELP[0])
            assert len(bodies) == 1 and "inline_data" in str(bodies[0])
            assert result["state"] == "stopped" and not c.data("say")

    asyncio.run(run())


@pytest.mark.parametrize("case", ("stop", "pause", "timeout"))
def test_pause_or_stop_cancels_a_stalled_crop_upload(tmp_path, monkeypatch, case):
    async def run():
        async with fixture(tmp_path, monkeypatch, button=None) as c:
            s = c.session
            closed = asyncio.Event()

            async def block():
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    closed.set()  # even a provider emitting one last chunk cannot answer

            c.respond = block
            if case == "timeout":
                s.cfg.max_seconds = 0.05
            async with asyncio.timeout(1):
                s.cfg.stt = "fake:" + HELP[0]
                await s.listen(b"\x00\x10\x00\xf0" * 36000, point=POINT, request_id="evt_pt")
                await c.ready.wait()
                if case == "stop":
                    await s.stop()
                if case == "pause":
                    s.note_frames_held("paused")
                await closed.wait()
                await asyncio.gather(s.job, return_exceptions=True)
            assert c.data("task.updated")[-1]["state"] == "stopped"
            assert not c.data("say") and not s.current

    asyncio.run(run())


@pytest.mark.parametrize("case", ("replaced", "appeared", "vanished", "other", "heartbeat"))
def test_only_the_pointed_control_must_stay_the_same_during_transcription(tmp_path, monkeypatch, case):
    async def run():
        async with fixture(tmp_path, monkeypatch, button=None if case == "appeared" else ICON) as c:

            async def recognize(*args):
                field = dict(PRIVATE, value="Updated") if case == "other" else PRIVATE
                button = dict(ICON, title="Archive") if case == "replaced" else ICON
                c.frame(field, *([] if case == "vanished" else [button]))
                c.session.ring.newest().meta.update(META)
                return NAMES[0]

            c.session.transcribe = recognize
            result = await speak(c, NAMES[0])
            expected = case in ("other", "heartbeat")
            assert result["state"] == ("done" if expected else "stopped")
            assert c.data("say") == ([{"text": "Search"}] if expected else [])
            assert not c.emitted

    asyncio.run(run())


@pytest.mark.parametrize("rejected", (False, True))
def test_spoken_static_label_also_needs_the_original_mac_window(tmp_path, monkeypatch, rejected):
    async def run():
        async with fixture(tmp_path, monkeypatch, button=dict(BUTTON, role="AXStaticText", value="Ready")) as c:
            if rejected:
                c.proof = lambda _: {}
            result = await speak(c, "Read this label")
            assert len(c.data("point.check")) == 1 and not c.emitted
            assert result["state"] == ("stopped" if rejected else "done")
            assert c.data("say") == ([] if rejected else [{"text": "Ready"}])

    asyncio.run(run())
