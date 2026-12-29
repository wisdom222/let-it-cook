"""Audio: sources (WAV, mic), energy VAD, pluggable STT, voice pipeline."""

from importlib import import_module

# A recognition worker needs neither cloud speech nor the voice loop.
_MODULES = {
    **dict.fromkeys(("mic_chunks", "read_wav", "wav_chunks", "write_wav"), "sources"),
    **dict.fromkeys(("FakeSTT", "make_stt"), "stt"),
    **dict.fromkeys(("EnergyVAD", "rms_dbfs"), "vad"),
    **dict.fromkeys(("VoiceEvent", "VoicePipeline"), "voice"),
}
__all__ = list(_MODULES)


def __getattr__(name):
    if name not in _MODULES:
        raise AttributeError(name)
    value = getattr(import_module(f".{_MODULES[name]}", __name__), name)
    globals()[name] = value
    return value
