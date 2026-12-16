"""Measure a real downloaded recognizer on generated 24 kHz Mac speech. Never operate the Mac."""

import argparse
import hashlib
import resource
import statistics
import subprocess
import time
import unicodedata
import wave
from pathlib import Path

from letitcook import instant
from letitcook.audio import local_speech
from letitcook.audio.utterance import clean_transcript, heard_speech, is_stop
from letitcook.elements import ElementTable

# In each set, 16 direct requests, two stop words and two negative cases.
CASES = {
    "zh": (
        "向下滚动|向上滚动|点击这里|双击这里|打开日历|打开备忘录|打开计算器|点击搜索按钮|下一个标签页|"
        "返回上一页|放大|缩小|向下翻一页|向上翻半页|刷新页面|读一下这个标签|停止|取消|不要点击这里|打开日历然后发邮件"
    ),
    "en": (
        "Scroll down|Scroll up|Click here|Double click here|Open Calendar|Open Notes|Open Calculator|"
        "Click the Search button|Next tab|Go back|Zoom in|Zoom out|Page down|Scroll up half a page|"
        "Refresh the page|Read this label|Stop|Cancel|Do not click here|Open Calendar then send an email"
    ),
}
VOICES = {"zh": ["Tingting", "Meijia"], "en": ["Samantha", "Daniel"]}


def direct(text, table):
    """Compare proposed intents only. Never connect to an app or execute a command."""
    intent = instant.match(text, app="Safari") or instant.named(text, table) or instant.label_request(text)
    return (intent.kind, intent.text.casefold()) if intent and intent.kind == "open" else intent


def synthesize(voice, rate, text):
    folder = Path(".scratch/synthetic-speech")
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(f"{voice}/{rate}/{text}".encode()).hexdigest()[:24]
    clip = folder / (name + ".wav")
    if not clip.exists():
        subprocess.run(
            ["/usr/bin/say", "-v", voice, "-r", str(rate), "-o", str(clip), "--data-format=LEI16@24000", "--", text],
            check=True,
        )
    with wave.open(str(clip), "rb") as stream:
        assert (stream.getnchannels(), stream.getframerate(), stream.getsampwidth()) == (1, 24000, 2)
        pcm = stream.readframes(stream.getnframes())
    assert heard_speech(pcm, 24000), f"Silent synthetic clip from {voice}"
    return pcm


def normalize(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("model", choices=local_speech.MODELS)
    ap.add_argument("--reference", action="store_true", help="Use the reviewed Freefall recognizer from PYTHONPATH")
    ap.add_argument("--auto", action="store_true", help="Omit the language hint")
    ap.add_argument("--quick", action="store_true", help="One voice and rate per language")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    recognizer = local_speech
    if args.reference:
        from freefall.audio import local_speech as recognizer

    if args.model not in recognizer.MODELS:
        ap.error("This recognizer has no such model.")
    if why := recognizer.problem(args.model):
        ap.error(why)
    print("Generating synthetic clips with macOS speech synthesis…", flush=True)
    samples = [
        (lang, voice, rate, i, text, synthesize(voice, rate, text))
        for lang, voices in VOICES.items()
        for voice in (voices[:1] if args.quick else voices)
        for rate in ([175] if args.quick else [155, 215])
        for i, text in enumerate(CASES[lang].split("|"))
    ]
    start = time.perf_counter()
    model = recognizer.Model(args.model)
    print(
        f"{recognizer.__name__}, {args.model} load {time.perf_counter() - start:.3f}s, auto detection {args.auto}",
        flush=True,
    )
    model.transcribe(samples[0][-1], 24000, "" if args.auto else samples[0][0])
    failed = False
    for lang in CASES:
        label = "搜索" if lang == "zh" else "Search"
        button = dict(role="AXButton", title=label, x=10, y=10, w=60, h=25)
        table = ElementTable("synthetic", 1, 100, 80, {1: button})
        times = []
        hits = targets = wrong = 0
        exact = stops = false_actions = total_stops = 0
        for code, voice, rate, i, text, pcm in samples:
            if code != lang:
                continue
            start = time.perf_counter_ns()
            raw = model.transcribe(pcm, 24000, "" if args.auto else lang)
            times.append((time.perf_counter_ns() - start) / 1e6)
            output = clean_transcript(raw)
            if normalize(output) == normalize(text):
                exact += 1
            elif args.verbose:
                print(voice, rate, repr(text), "→", repr(output), flush=True)
            found = direct(output, table)
            if i < 16:
                target = direct(text, table)
                assert target is not None, text
                targets += 1
                hits += int(target == found)
                wrong += int(found is not None and target != found)
            else:
                if i < 18:
                    total_stops += 1
                    stops += int(is_stop(output))
                false_actions += int(found is not None)
        tail = sorted(times)[int(len(times) * 0.95) - 1]
        print(
            f"{lang} {exact}/{len(times)} exact, stops {stops}/{total_stops}, "
            f"direct {hits}/{targets} ({wrong} wrong), stops/negatives triggering direct actions {false_actions}, "
            f"p50 {statistics.median(times):.1f} ms, p95 {tail:.1f} ms",
            flush=True,
        )
        failed |= bool(false_actions or wrong)
    for name in ["cough", "silence", "en_stop"]:
        with wave.open(f"tests/fixtures/voice/{name}.wav", "rb") as stream:
            pcm = stream.readframes(stream.getnframes())
            rate = stream.getframerate()
        output = (
            clean_transcript(model.transcribe(pcm, rate, "" if args.auto else "en")) if heard_speech(pcm, rate) else ""
        )
        print(f"Fixture {name} → {output!r}")
        failed |= not is_stop(output) if name == "en_stop" else bool(output)
    print(f"Peak process RSS {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20:.0f} MiB")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
