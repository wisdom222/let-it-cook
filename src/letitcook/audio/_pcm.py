"""Bounded PCM16 operations using the Mac's Accelerate framework."""

import math
from ctypes import CDLL, POINTER, c_char_p, c_double, c_long, c_short, c_ulong

_dsp = CDLL("/System/Library/Frameworks/Accelerate.framework/Accelerate")
_vector = POINTER(c_double)


def _bind(function, *args):
    function.restype, function.argtypes = None, args
    return function


_convert = _bind(_dsp.vDSP_vflt16D, c_char_p, c_long, _vector, c_long, c_ulong)
_energy = _bind(_dsp.vDSP_svesqD, _vector, c_long, _vector, c_ulong)
_ramp = _bind(_dsp.vDSP_vrampD, _vector, _vector, _vector, c_long, c_ulong)
_interpolate = _bind(_dsp.vDSP_vlintD, _vector, _vector, c_long, _vector, c_long, c_ulong, c_ulong)
_truncate = _bind(_dsp.vDSP_vfix16D, _vector, c_long, POINTER(c_short), c_long, c_ulong)
_positions = (c_double * 4096)()
_ramp(c_double(0), c_double(1.5), _positions, 1, len(_positions))


def _blocks(pcm):
    pcm = bytes(pcm)  # immutable even while the native calls release the GIL
    # Three 16-bit samples per two outputs. Each block starts on a triple.
    size = 3 * len(_positions)
    for i in range(0, len(pcm), size):
        raw = pcm[i : i + size]
        if n := len(raw) // 2:
            samples = (c_double * n)()
            _convert(raw, 1, samples, 1, n)
            yield samples


def rms(pcm: bytes) -> float:
    """Double precision keeps squared PCM16 sums exact across a full recording."""
    total, count, energy = 0, 0, c_double()
    for samples in _blocks(pcm):
        _energy(samples, 1, energy, len(samples))
        total += int(energy.value)
        count += len(samples)
    return math.sqrt(total / count) / 32768 if count else 0.0


def downsample_3_2(pcm: bytes) -> bytes:
    """24 to 16 kHz. The final position leaves at least one neighbor for interpolation."""
    out = bytearray()
    for samples in _blocks(pcm):
        if n := 2 * len(samples) // 3:
            values, result = (c_double * n)(), (c_short * n)()
            _interpolate(samples, _positions, 1, values, 1, n, len(samples))
            _truncate(values, 1, result, 1, n)
            out.extend(result)
    return bytes(out)
