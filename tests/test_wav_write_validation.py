import pytest

from letitcook.audio.sources import write_wav
from letitcook.audio.stt import pcm_to_wav


@pytest.mark.parametrize(
    ("pcm", "rate"),
    [(b"\x00", 16000), (b"ab", 0), (b"ab", 0.1), (b"ab", float("nan")), (b"ab", 2**31)],
)
def test_invalid_pcm_does_not_replace_an_existing_wav(tmp_path, pcm, rate):
    path = tmp_path / "recording.wav"
    write_wav(path, b"\x00\x00" * 10, 16000)
    original = path.read_bytes()
    with pytest.raises(ValueError):
        write_wav(path, pcm, rate)
    assert path.read_bytes() == original
    with pytest.raises(ValueError):
        pcm_to_wav(pcm, rate)


@pytest.mark.parametrize("rate", [8000, 16000, 24000, 44100, 48000])
def test_recordings_and_recognition_use_identical_pcm(tmp_path, rate):
    path = tmp_path / "audio.wav"
    pcm = b"\x00\x80\xff\xff\x00\x00\xff\x7f" * 43
    write_wav(path, pcm, rate)
    assert pcm_to_wav(pcm, rate) == path.read_bytes()
