import runpy
import struct
from pathlib import Path

import pytest

from letitcook.bench_live import voiced_span
from letitcook.elements import ElementTable


@pytest.mark.parametrize(("rate", "samples"), [(1000, 21), (20, 1)])
def test_voiced_span_ends_at_the_last_sample_of_a_short_frame(rate, samples):
    pcm = struct.pack("<h", 16000) * samples

    assert voiced_span(pcm, rate) == pytest.approx((0, samples / rate))


def test_speech_score_uses_the_resolved_action_and_preserves_literal_arguments():
    direct = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/bench_speech.py"))["direct"]
    button = dict(role="AXButton", title="Search", x=5, y=5, w=30, h=15)
    table = ElementTable("test", 1, 100, 80, {1: button})
    request = "Click the Search button"
    hit = direct(request, table)
    assert hit and hit == direct(request.lower(), table)
    assert hit != direct(request, ElementTable("test", 1, 100, 80, {2: button}))
    assert direct("Open Notes", table) == direct("open notes", table)
    assert direct("Open Notes", table) != direct("Open Notes and Mail", table)
    for verb in ("type ", "open https://example.com/"):
        assert direct(verb + "Title", table) != direct(verb + "title", table)
