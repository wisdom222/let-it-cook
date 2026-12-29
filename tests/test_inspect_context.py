"""Keep the planner's zooms and accessibility hints tied to the same region."""

import asyncio
from types import SimpleNamespace

import pytest
from PIL import Image

from letitcook.capture import encode_jpeg
from letitcook.commands import parse_line
from letitcook.types import DisplayGeometry, Frame

from test_guide import guide_brain
from test_server import frame as packet
from test_unreadable_reply_retry import PARSE, ProviderError


@pytest.mark.parametrize("problem", ["format", "transport"])
@pytest.mark.parametrize("change", ["none", "heartbeat", "back", "window", "pending", "metadata", "evicted", "paused"])
def test_retries_reuse_zoom_only_while_the_original_view_is_continuous(problem, change):
    brain, _ = guide_brain([])
    first = brain.ring.newest()
    brain._inspect(parse_line("inspect 4 5 10 8"), first)
    calls = []

    def push(jpeg=first.jpeg, **meta):
        brain.ring.push(Frame(jpeg, first.width, first.height, first.t, meta=meta))

    async def stream(messages, *, images, **kwargs):
        calls.append((messages[-1].content, images))
        if len(calls) == 1:
            if change == "back":
                push(packet(color="black")[13:])
                push()
            if change == "window":
                push(window_revision=8)
                push()
            if change == "paused":
                brain.ring.set_held(True)
                brain.ring.set_held(False)
                push()
            if change == "metadata":
                first.meta.update(region=[100, 200, first.width, first.height])
            if change == "evicted":
                for _ in range(4):
                    push()
            if change in ("heartbeat", "pending"):
                push(client_ts=1, meta_received=change == "heartbeat")
            if problem == "format":
                raise ProviderError(PARSE)
            raise ProviderError("busy", status=503, retry_after="0")
        yield 'say "Ready"\n'

    brain.provider.stream = stream
    result = asyncio.run(brain.run("Explain the field"))
    if change in ("none", "heartbeat"):
        assert result.status == "done" and result.turns == 1
        (text, images), (retry, resent) = calls
        assert images is resent and len(images) == 2 and text in retry
        assert retry.count("Image 2 shows inspect (4, 5, 14, 13)") == 1
    else:
        assert len(calls) == 1 and result.status != "done"


@pytest.mark.parametrize("history", [1, 4])
@pytest.mark.parametrize("change", ["display", "scale", "region", "windows", "window_revision", "return", "hold"])
def test_zoom_and_ax_never_cross_a_change_of_view(history, change):
    brain, _ = guide_brain(['say "OK"\n'])
    brain.cfg.frames_per_turn = history
    old = brain.ring.newest()
    old.display = DisplayGeometry(1, -300, -50, 256, 192)
    old.meta.update(display=1, scale=2, region=[-300, -50, 256, 192], windows=1, window_revision=1)
    brain.ax_chain = lambda x, y: [SimpleNamespace(label=lambda: "old document")]
    brain._inspect(parse_line("inspect 1 2 20 15"), old)

    def push(**meta):
        brain.ring.push(Frame(old.jpeg, old.width, old.height, 0.4, display=old.display, meta=old.meta | meta))

    if change == "hold":
        brain.ring.set_held(True)
        brain.ring.set_held(False)
        push()
    elif change == "return":
        push(region=[-400, -50, 256, 192])
        push()
    else:
        push(**{change: [-301, -50, 256, 192] if change == "region" else 3})
    asyncio.run(brain.run("Explain the field"))
    call = brain.provider.calls[0]
    assert call["images"] == 1 and "old document" not in call["messages"][1].content
    assert "shows inspect" not in call["messages"][1].content


@pytest.mark.parametrize("changed", [False, True])
def test_an_inspection_uses_one_current_copy_and_no_stale_pixels(changed):
    brain, _ = guide_brain(['say "OK"\n'])
    old = brain.ring.newest()
    for _ in range(3):
        brain._inspect(parse_line("inspect 1 2 20 15"), old)
    jpeg = packet(color="black")[13:] if changed else old.jpeg
    brain.ring.push(Frame(jpeg, old.width, old.height, 0.2))
    asyncio.run(brain.run("Explain the field"))
    call = brain.provider.calls[0]
    assert call["images"] == (1 if changed else 2)
    assert call["messages"][1].content.count("shows inspect") == int(not changed)


def test_animation_away_from_the_box_keeps_only_the_unchanged_zoom():
    brain, _ = guide_brain(['say "OK"\n'])
    old = brain.ring.newest()
    brain._inspect(parse_line("inspect 0 0 32 32"), old)
    brain._inspect(parse_line("inspect 96 64 32 32"), old)
    image = Image.new("RGB", (old.width, old.height), "white")
    image.paste("black", (112, 80, 128, 96))
    brain.ring.push(Frame(encode_jpeg(image), *image.size, 0.2))
    asyncio.run(brain.run("Explain the fields"))
    call = brain.provider.calls[0]
    assert call["images"] == 2 and "shows inspect (0, 0, 32, 32)" in call["messages"][1].content
    assert "shows inspect (96" not in call["messages"][1].content


@pytest.mark.parametrize("delivered", [True, False])
def test_final_reply_does_not_decode_an_unused_zoom(monkeypatch, delivered):
    answer = 'say "Enter a name."\n'
    first = "inspect 0 0 10 10\n" + (answer if delivered else "")
    brain, _ = guide_brain([first + 'done "Explained"\n', answer])
    monkeypatch.setattr(Image, "open", lambda *_: pytest.fail("unused zoom"))
    result = asyncio.run(brain.run("Explain the field"))
    assert result.status == "done" and brain.said == ["Enter a name."]
    assert [call["images"] for call in brain.provider.calls] == ([1] if delivered else [1, 1])


@pytest.mark.parametrize("screens", [1, 2, 3])
def test_inspect_numbers_crops_after_the_actual_screen_frames(screens):
    brain, _ = guide_brain(["inspect 96 64 80 70\ninspect 4 5 10 8\n", 'say "OK"\n'])
    brain.cfg.frames_per_turn = 3
    frame = brain.ring.newest()
    for i in range(1, screens):
        brain.ring.push(Frame(frame.jpeg, frame.width, frame.height, 0.1 + i))
    asyncio.run(brain.run("Explain the fields"))

    call = brain.provider.calls[1]
    context = call["messages"][1].content
    assert call["images"] == screens + 2
    assert f"image {screens} for screen coordinates" in context
    assert f"Image {screens + 1} shows inspect (96, 64, 128, 96)" in context
    assert f"Image {screens + 2} shows inspect (4, 5, 14, 13)" in context


@pytest.mark.parametrize(
    ("region", "center"),
    [
        ("96 64 80 70", (112, 80)),  # clipped right and bottom
        ("-8 -4 20 14", (6, 5)),  # clipped left and top
        ("4 5 1 1", (4.5, 5.5)),  # one pixel
    ],
)
def test_inspect_queries_the_center_of_the_visible_pixels(region, center):
    brain, _ = guide_brain([f"inspect {region}\n", 'say "OK"\n'])
    brain.ring.newest().display = DisplayGeometry(1, -300, -50, 256, 192)
    seen = []
    brain.ax_chain = lambda x, y: seen.append((x, y)) or []
    asyncio.run(brain.run("Explain the field"))
    assert seen == [(-300 + 2 * center[0], -50 + 2 * center[1])]
    assert brain.provider.calls[1]["images"] == 2


def test_outside_inspect_does_not_report_an_unrelated_edge_control():
    brain, _ = guide_brain(["inspect 180 120 20 10\n", 'say "OK"\n'])
    brain.ring.newest().display = DisplayGeometry(1, 0, 0, 128, 96)
    seen = []
    brain.ax_chain = lambda x, y: seen.append((x, y)) or []
    asyncio.run(brain.run("Explain the field"))
    assert not seen
    call = brain.provider.calls[1]
    assert call["images"] == 1
    assert "outside the screenshot" in call["messages"][1].content
