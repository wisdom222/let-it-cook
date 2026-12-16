"""Offline checks in the bundled interpreter, both before signing and after mounting."""

import importlib
import io
import py_compile
import sys
from pathlib import Path


def check_runtime():
    import httpx
    import letitcook
    import numpy as np
    import onnxruntime as ort
    from letitcook.audio.local_speech import _wave
    from onnxruntime.datasets import get_example
    from PIL import Image

    for name in (
        "letitcook.cli",
        "letitcook.server",
        "websockets",
        "objc",
        "Quartz",
        "AppKit",
        "ScreenCaptureKit",
        "mcp",
        "cryptography",
        "pydantic_core",
        "onnx_asr.models.nemo",
        "onnx_asr.models.whisper",
        "onnx_asr.preprocessors.numpy_preprocessor",
    ):
        importlib.import_module(name)
    with httpx.Client(trust_env=False) as client:
        client.build_request("GET", "https://example.invalid")
    for fmt in ("JPEG", "PNG"):
        Image.new("RGB", (16, 16)).save(io.BytesIO(), format=fmt)
    # The optional speech stack is present in every image. Test extreme
    # samples, fractional midpoints, incomplete triples and an odd byte.
    pcm = np.array([1, 32767, 32767, 0, -32768, -32768, 3, -1, 0, 4, 5], np.int16)
    for n in range(len(pcm) + 1):
        wave = _wave(np, pcm[:n].tobytes() + b"\0", 24000)
        expected = np.array([1, 32767, 0, -32768, 3, -0.5, 4], np.float32)[: n * 2 // 3] / 32768
        assert wave.dtype == np.float32 and np.array_equal(wave, expected)
    session = ort.InferenceSession(get_example("mul_1.onnx"), providers=["CPUExecutionProvider"])
    x = np.arange(6, dtype=np.float32).reshape(3, 2)
    (y,) = session.run(None, {"X": x})
    assert np.array_equal(y, x * (x + 1))
    return Path(letitcook.__file__).parent


def prepare(root):
    # Cache our package and just the loaded dependencies. Other .py sources
    # can still load on demand. -B prevents writes inside the signed bundle.
    sources = set(check_runtime().rglob("*.py"))
    for module in tuple(sys.modules.values()):
        path = getattr(module, "__dict__", {}).get("__file__")
        if path and path.endswith(".py"):
            sources.add(Path(path).resolve())
    sources = {p for p in sources if p.is_relative_to(root) and p.is_file()}
    for source in sources:
        py_compile.compile(
            str(source),
            dfile="/" + str(source.relative_to(root)),
            doraise=True,
            invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
        )
    print(sys.version.split()[0], len(sources), "modules selected")


if __name__ == "__main__":
    if not sys.prefix.endswith("/brain/python") or not sys.flags.isolated or not sys.dont_write_bytecode:
        raise SystemExit("Run only with the bundled interpreter and -I -B.")
    if sys.argv[1:] == ["--prepare"]:
        prepare(Path(sys.prefix).resolve())
    else:
        check_runtime()
