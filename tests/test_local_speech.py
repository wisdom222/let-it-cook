"""On-device speech-to-text: catalog and install, offline."""

import ast
import asyncio
import hashlib
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import httpx
import pytest

from letitcook.audio import local_speech
from letitcook.audio.stt import make_stt
from letitcook.cli import main
from letitcook.config import Config

SPEC = "whisper:small"


@pytest.fixture
def files(monkeypatch, tmp_path):
    monkeypatch.setattr(local_speech, "_model", None)  # the tiny fixture replaces an installed model of the same name
    data = {"a.onnx": b"a" * 5000, "vocab.txt": b"b" * 10}
    remote = {"a.onnx": "onnx/a.onnx", "vocab.txt": "vocab.txt"}
    files = {n: (remote[n], len(d), hashlib.sha256(d).hexdigest()) for n, d in data.items()}
    monkeypatch.setitem(
        local_speech.MODELS, SPEC, local_speech.LocalModel("tiny", "org/tiny", "abc123", files, "whisper", "int8")
    )
    monkeypatch.setattr(local_speech, "other_copies", lambda: [])
    monkeypatch.setenv("LET_IT_COOK_MODELS_DIR", str(tmp_path / "models"))
    return data


def web(data, seen=None):
    def handler(request):
        name = request.url.path.rsplit("/", 1)[-1]
        if seen is not None:
            seen.append(str(request.url))
        return httpx.Response(200, content=data[name]) if name in data else httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_install_downloads_a_pinned_revision_and_reports_progress(files):
    seen, steps = [], []
    assert not local_speech.installed(SPEC)
    folder = local_speech.install(SPEC, steps.append, http=web(files, seen))
    assert local_speech.installed(SPEC) and (folder / "a.onnx").read_bytes() == files["a.onnx"]
    assert all(u.startswith("https://huggingface.co/org/tiny/resolve/abc123/") for u in seen)
    assert steps == sorted(steps) and steps[-1] == 1.0
    local_speech.remove(SPEC)
    assert not local_speech.installed(SPEC)


def test_speech_worker_loads_only_the_local_path_and_public_imports_still_work():
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            """
import sys
sys.path.insert(0, sys.argv[1])
from letitcook.audio import worker
assert 'httpx' not in sys.modules
assert all('letitcook.audio.' + name not in sys.modules for name in ('voice', 'early', 'stt'))
from letitcook import audio
from letitcook.audio import *
assert all(globals()[name] is getattr(audio, name) for name in audio.__all__)
assert not hasattr(audio, 'absent')
from letitcook import cli, server
from letitcook.audio.stt import can_retry_locally, LocalSpeechError
from letitcook.server.session import _transcription_error
from letitcook.providers import provider_lifetime
import asyncio
async def offline():
    async with provider_lifetime():
        cfg = cli._config_from_args(cli.build_parser().parse_args(["serve", "--stt", "off", "--provider", "fake"]))
        cli.serve_notes(cfg)
        cfg.stt = "sensevoice:small"
        assert can_retry_locally(cfg, LocalSpeechError("missing"))
        assert not can_retry_locally(cfg, RuntimeError("malformed reply"))
        assert "On-device" in _transcription_error(cfg.stt, RuntimeError())
        assert "httpx" not in sys.modules
asyncio.run(offline())
assert "httpx" not in sys.modules and "letitcook.providers.chatgpt" not in sys.modules
""",
            str(Path(local_speech.__file__).resolve().parents[2]),
        ],
        check=True,
    )


def test_install_keeps_verified_files_and_repairs_only_corrupt_ones(files, monkeypatch):
    with web(files) as client:
        folder = local_speech.install(SPEC, http=client)
    stats = {name: (folder / name).stat() for name in files}
    with monkeypatch.context() as m:
        m.setattr(httpx, "Client", lambda **kw: pytest.fail("started HTTP for a verified model"))
        m.setattr(local_speech.tempfile, "mkstemp", lambda **kw: pytest.fail("rewrote a verified file"))
        steps = []
        assert local_speech.install(SPEC, steps.append) == folder
        assert steps == sorted(steps) and steps[-1] == 1
    assert all((folder / name).stat().st_mtime_ns == stat.st_mtime_ns for name, stat in stats.items())
    (folder / "vocab.txt").write_bytes(b"q" * len(files["vocab.txt"]))
    seen = []
    with web(files, seen) as client:
        local_speech.install(SPEC, http=client)
        assert not client.is_closed
    assert len(seen) == 1 and seen[0].endswith("/vocab.txt")
    assert (folder / "a.onnx").stat().st_ino == stats["a.onnx"].st_ino
    assert (folder / "vocab.txt").read_bytes() == files["vocab.txt"]


def test_overlapping_speech_installs_keep_each_download_intact(files):
    second_folder = None

    def progress(_):
        nonlocal second_folder
        if second_folder is None:
            # Pause the first write while the other installer completes.
            with web(files) as other_client:
                second_folder = local_speech.install(SPEC, http=other_client)

    with web(files) as client:
        folder = local_speech.install(SPEC, progress, http=client)

    assert folder == second_folder
    assert all((folder / name).read_bytes() == data for name, data in files.items())
    assert not list(folder.glob("*.part"))


def test_reinstall_detaches_links_without_downloading(files, tmp_path):
    with web(files) as client:
        folder = local_speech.install(SPEC, http=client)
    for name in files:
        target = folder / name
        source = target.rename(tmp_path / name)
        (target.hardlink_to if name == "a.onnx" else target.symlink_to)(source)
    with web({}) as client:
        local_speech.install(SPEC, http=client)
    for name, data in files.items():
        (tmp_path / name).write_bytes(b"replaced")
        assert (folder / name).read_bytes() == data


def test_install_can_reuse_all_files_from_a_single_pass_iterator(files, tmp_path):
    other = tmp_path / "other"
    (other / "tiny/onnx").mkdir(parents=True)
    for name, (remote, _, _) in local_speech.MODELS[SPEC].files.items():
        (other / "tiny" / remote).write_bytes(files[name])
    with web({}) as client:
        local_speech.install(SPEC, copies=iter([other]), http=client)
    assert local_speech.installed(SPEC)


def test_a_wrong_or_failed_download_never_looks_installed(files):
    with pytest.raises(local_speech.LocalSpeechError, match="not the expected"):
        local_speech.install(SPEC, http=web({**files, "a.onnx": b"x" * 5000}))
    with pytest.raises(local_speech.LocalSpeechError, match="Download failed"):
        local_speech.install(SPEC, http=web({"a.onnx": files["a.onnx"]}))
    assert not local_speech.installed(SPEC) and not list(local_speech.model_dir(SPEC).glob("*.part"))


def test_install_reuses_a_verified_copy(files, tmp_path):
    other = tmp_path / "other"
    (other / "tiny/onnx").mkdir(parents=True)
    (other / "tiny/onnx/a.onnx").write_bytes(files["a.onnx"])
    (other / "tiny/vocab.txt").write_bytes(b"z" * 10)  # right size, wrong content
    seen = []
    local_speech.install(SPEC, copies=[other], http=web(files, seen))
    assert local_speech.installed(SPEC) and [u.rsplit("/", 1)[-1] for u in seen] == ["vocab.txt"]


def test_speech_model_command(files, monkeypatch, capsys):
    monkeypatch.setattr(local_speech, "python_supported", lambda: True)
    monkeypatch.setattr(local_speech, "runtime_available", lambda: True)
    assert main(["speech-model", "status"]) == 0
    out = capsys.readouterr().out
    assert f"{SPEC} missing\n" in out and "needs-runtime" not in out
    monkeypatch.setattr(local_speech, "installed", lambda spec: True)
    monkeypatch.setattr(local_speech, "runtime_available", lambda: False)
    assert main(["speech-model", "status"]) == 0
    out = capsys.readouterr().out  # a model without the extra cannot run, so it is offered again
    assert out.startswith("needs-runtime\n") and f"{SPEC} missing\n" in out
    monkeypatch.setattr(local_speech, "python_supported", lambda: False)
    assert main(["speech-model", "status"]) == 0 and capsys.readouterr().out == "unavailable\n"
    assert (
        main(["speech-model", "install", SPEC]) == 1
        and "error On-device speech needs Python 3.12" in capsys.readouterr().out
    )


@pytest.fixture
def no_extra(monkeypatch):
    """A brain without the local-stt extra. Any attempt to install Python
    packages at runtime fails the test: the extra ships with the brain."""
    monkeypatch.setattr(local_speech, "python_supported", lambda: True)
    monkeypatch.setattr(local_speech, "runtime_available", lambda: False)
    for module, name in (
        (subprocess, "run"),
        (subprocess, "Popen"),
        (subprocess, "call"),
        (subprocess, "check_call"),
        (subprocess, "check_output"),
        (os, "system"),
        (asyncio, "create_subprocess_exec"),
        (asyncio, "create_subprocess_shell"),
    ):
        monkeypatch.setattr(module, name, lambda *a, _n=name, **k: pytest.fail(f"{_n} ran {a[:1]!r} at runtime"))


def test_without_the_extra_install_says_so_and_installs_nothing(files, no_extra, monkeypatch, capsys):
    monkeypatch.setattr(local_speech, "install", lambda *a: pytest.fail("downloaded a model that cannot run"))
    assert main(["speech-model", "install", SPEC]) == 1
    out = capsys.readouterr().out
    assert out.startswith("error On-device speech is not part of this brain") and "make app" in out


def test_nothing_installs_python_packages_at_runtime():
    for name in ("install_runtime", "runtime_pins", "_installer"):
        assert not hasattr(local_speech, name), name


# An installer in an argv list ("pip", "-m", "ensurepip", "uv") or a shell
# command line that starts with one. Hints such as "... needs pip install ..."
# in an error message are words in a sentence and do not match.
INSTALLER_ARG = {"pip", "pip3", "uv", "ensurepip", "get-pip.py"}
INSTALLER_SHELL = re.compile(r"^\s*(\S*/)?(pip3?|uv|python3?\s+-m\s+(pip|ensurepip))(\s|$)")


def installer_uses(source: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import | ast.ImportFrom):
            names = [a.name for a in node.names] + [getattr(node, "module", None) or ""]
            found += [f"import {n}" for n in names if n.split(".")[0] in {"pip", "ensurepip"}]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value in INSTALLER_ARG or INSTALLER_SHELL.match(node.value):
                found.append(repr(node.value))
    return found


def test_the_guard_catches_an_installer_in_code_and_skips_hints():
    assert installer_uses('subprocess.run([sys.executable, "-m", "pip", "install", "x"])') == ["'pip'"]
    assert installer_uses('os.system("uv pip install x")') == ["'uv pip install x'"]
    assert installer_uses("import ensurepip") == ["import ensurepip"]
    assert installer_uses('raise RuntimeError("needs the extra: pip install x")') == []


def test_no_brain_code_runs_an_installer():
    # The brain ships its extras; no code path may install packages at
    # runtime, whatever it would call (subprocess, os.system, asyncio).
    src = Path(__file__).parents[1] / "src"
    hits = [
        f"{p.relative_to(src)}: {u}"
        for p in sorted(src.rglob("*.py"))
        for u in installer_uses(p.read_text(encoding="utf-8"))
    ]
    assert hits == []


def test_a_missing_extra_is_explained(files, no_extra, capsys):
    with pytest.raises(local_speech.LocalSpeechError, match="not part of this brain .the local-stt extra."):
        local_speech._run(SPEC, b"")
    assert main(["run", "--voice-file", "x.wav", "--stt", SPEC, "--provider", "fake:demo"]) == 2


def test_the_extra_stays_out_of_the_default_install():
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    extra = {p.split("==")[0] for p in project["optional-dependencies"]["local-stt"]}
    assert {"onnx-asr", "onnxruntime", "numpy"} <= extra
    assert not extra & {p.split("==")[0] for p in project["dependencies"]}


@pytest.mark.parametrize("model", local_speech.MODELS)
def test_local_speech_needs_no_key(model):
    from letitcook.cli import serve_notes

    cfg = Config(provider="fake:demo", decider="local", stt=model)
    assert serve_notes(cfg) == [] and cfg.stt == model


def test_the_catalog_is_pinned_and_each_spec_makes_a_recognizer():
    for spec, m in local_speech.MODELS.items():
        assert len(m.revision) == 40 and all(len(sha) == 64 and size > 0 for _, size, sha in m.files.values())
        assert make_stt(spec, Config()).name == spec
    assert len({m.folder for m in local_speech.MODELS.values()}) == len(local_speech.MODELS)


def test_mac_and_brain_offer_the_same_speech_downloads():
    swift = Path(__file__).parents[1] / "app/Sources/LetItCookCore/Protocol.swift"
    catalog = swift.read_text().split("public static let all: [LocalSpeechModel] = [", 1)[1].split("    ]", 1)[0]
    assert set(re.findall(r'\.init\(id: "([^"]+)"', catalog)) == set(local_speech.MODELS)


def test_sensevoice_discards_events_and_keeps_words_separated_by_ctc_blanks():
    vocab = {1: "<|zh|>", 2: "<|Speech|>", 3: "哈", 4: "▁OK", 5: "<|nospeech|>", 6: "<|Cough|>"}
    assert local_speech._speech_text([1, 2, 3, 3, 0, 3, 4, 4], vocab) == "哈哈 OK"
    assert local_speech._speech_text([1, 5, 2, 4], vocab) == ""
    assert local_speech._speech_text([1, 6, 4], vocab) == ""
    assert local_speech._speech_text([0, 0], vocab) == ""


def test_sensevoice_trims_only_digital_silence_before_splitting():
    np = pytest.importorskip("numpy")
    model = object.__new__(local_speech.SenseVoice)
    model.meta = {"lang_auto": "auto"}
    chunks = []
    model.decode = lambda samples, lang: chunks.append(samples) or "heard"
    rate = local_speech.RATE
    wave = np.zeros(32 * rate, dtype=np.float32)
    assert model.recognize(wave[:0], sample_rate=rate) == "" and not chunks
    assert model.recognize(wave, sample_rate=rate) == "" and not chunks
    wave[rate], wave[rate * 3], wave[rate * 4] = 1 / 65536, 0.5, -1 / 65536
    assert model.recognize(wave, sample_rate=rate) == "heard"
    assert len(chunks) == 1
    np.testing.assert_array_equal(chunks[0], wave[rate : rate * 4 + 1])
    # Already trimmed edges must survive a long dictation split too.
    wave[0], wave[-1] = -1 / 65536, 1 / 65536
    chunks.clear()
    assert model.recognize(wave, sample_rate=rate) == "heard heard"
    np.testing.assert_array_equal(np.concatenate(chunks), wave)


@pytest.mark.parametrize("rate", [8000, 16000, 24000, 44100, 48000])
def test_local_model_checks_every_sample_including_block_edges(rate):
    n = rate // 10
    level = b"\xf8\x10"
    assert not local_speech.decodable(level * n, rate)
    assert not local_speech.decodable(level * (n - 2) + bytes(2), rate)
    assert local_speech.decodable(level * (n - 1) + bytes(2), rate)
    flat = level * 10241
    assert not local_speech.decodable(flat, rate)
    for offset in (0, 1, 4095, 4096, 8192, 12289, len(flat) - 1):
        changed = flat[:offset] + b"\0" + flat[offset + 1 :]
        assert local_speech.decodable(changed, rate)


def test_language_follows_the_user(monkeypatch):
    monkeypatch.setenv("LET_IT_COOK_SPEECH_LANGUAGE", "fr-FR")
    assert local_speech.language(("en", "de", "es", "fr")) == "fr"
