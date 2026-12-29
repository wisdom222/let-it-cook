"""Sample-for-sample checks for the integer and half-sample resampling paths."""

import array
import math

import pytest

from letitcook.audio.sources import resample
from letitcook.audio.vad import rms, rms_dbfs
from letitcook.live.agent import voiced
from letitcook.live.base import resample_pcm16


@pytest.mark.parametrize(
    ("src", "dst", "expected"),
    [
        (48_000, 16_000, [-32768, 32767, -9, 8]),
        (48_000, 24_000, [-32768, -1, 3, -9, 32767, 5]),
        # The averages include negative halves, positive halves and opposite extremes.
        (24_000, 16_000, [-32768, -2, 32767, 3, -9, 0, 8, 1]),
    ],
)
def test_downsample_pcm16_prefixes(src, dst, expected):
    samples = array.array("h", [-32768, -4, -1, 32767, 3, 4, -9, -32768, 32767, 8, 5, -2])
    # Try every final group length, including an input shorter than one output sample.
    for size in range(len(samples) + 1):
        pcm = samples[:size].tobytes()
        result = array.array("h", expected[: size * dst // src]).tobytes()
        assert resample(pcm, src, dst) == result
        assert resample_pcm16(pcm, src, dst) == (result or pcm[:2])


@pytest.mark.parametrize("length", [1, 2, 6143, 6144, 6145, 6146, 12289, 24581, 43010])
def test_mac_audio_at_block_boundaries(length):
    # Cross the last interpolation pair and the next block with unequal neighbors.
    samples = ([-32768, 32767, -325, 58, -1, 0, 470, 32767, -1564, -4096, -17] * (length // 11 + 1))[:length]
    pcm = array.array("h", samples).tobytes()
    expected = array.array("h")
    for index in range(length * 2 // 3):
        i = index * 3 // 2
        expected.append(int((samples[i] + samples[i + 1]) / 2) if index % 2 else samples[i])
    assert resample(pcm, 24000, 16000) == expected.tobytes()
    assert resample_pcm16(pcm + b"\xff", 24000, 16000) == (expected.tobytes() or pcm[:2])
    for step in (1, 4, 7):
        picked = samples[::step]
        assert rms(pcm + b"\0", step) == math.sqrt(sum(x * x for x in picked) / len(picked)) / 32768


def test_live_packet_and_file_keep_their_respective_interpolation_rounding():
    pcm = memoryview(array.array("h", [0, 32766, 0, 32766, 0]).tobytes())
    assert list(array.array("h", resample_pcm16(pcm, 16000, 24000))) == [0, 21844, 21844, 0, 21843, 21844, 0]
    assert list(array.array("h", resample(pcm, 16000, 24000))) == [0, 21844, 21844, 0, 21843, 21843, 0]


@pytest.mark.parametrize("buffer", [bytes, bytearray, memoryview])
def test_level_and_live_activity_preserve_the_pcm_sample_boundaries(buffer):
    samples = [0, 32767, -32768, 0] * 600 + [32767]
    pcm = buffer(array.array("h", samples).tobytes() + b"\xff")
    level = math.sqrt(sum(x * x for x in samples) / len(samples)) / 32768
    assert rms_dbfs(pcm) == 20 * math.log10(level)
    assert rms(pcm[:4800], 4) == 0
    assert voiced(pcm) and voiced(pcm[2:])
    assert rms_dbfs(pcm[-1:]) == -120.0


@pytest.mark.parametrize("offset", range(4))
def test_live_frame_pacing_uses_the_whole_signal(offset):
    # Shifting the sampling phase must not change the measured energy.
    for values, active in (([0, 440, 440, 440], True), ([440, 0, 0, 0], False)):
        pcm = array.array("h", (values[offset:] + values[:offset]) * 240).tobytes()
        assert voiced(pcm) is active
        assert voiced(bytes(9600) + pcm * 3) is active
    assert not voiced(bytes(4800) + b"\x00\x04")  # an isolated quiet tail


@pytest.mark.parametrize("src", [24_000, 48_000])
def test_downsample_rejects_incomplete_pcm16(src):
    with pytest.raises(ValueError):
        resample(b"\x01\x00\x02", src, 16_000)


@pytest.mark.parametrize("src", [16_000, 24_000, 48_000])
def test_live_resampling_only_converts_complete_samples(src):
    dst = 24_000 if src == 16_000 else 16_000
    for size in range(0, 20, 2):
        packet = bytes(range(size))
        assert resample_pcm16(packet + b"\xff", src, dst) == resample_pcm16(packet, src, dst)
