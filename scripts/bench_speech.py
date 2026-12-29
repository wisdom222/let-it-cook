"""Measure a real downloaded recognizer on generated 24 kHz Mac speech. Never operate the Mac."""

import argparse
import asyncio
import hashlib
import itertools
import json
import resource
import statistics
import subprocess
import time
import unicodedata
import wave
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from letitcook import instant
from letitcook.audio import local_speech
from letitcook.audio.early import EarlyTranscriber
from letitcook.audio.utterance import clean_transcript, heard_speech, is_stop
from letitcook.elements import ElementTable
from letitcook.server.recall import memory_question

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
# Ten direct questions and ten distractors in each language. No memory file is opened.
QUESTIONS = {
    "zh": (
        "我叫什么名字？|你还记得我的名字吗？|你应该怎么称呼我？|我让你用什么语言回答？|"
        "你应该用什么语言回复我？|我希望你用哪种语言回答？|我喜欢深色模式还是浅色模式？|我偏好浅色还是深色模式？|"
        "我在这个应用里常做什么？|我平时在这里做什么？|不要说出我的名字。|我的名字是小林。|我叫了辆车。|"
        "我喜欢深色模式。|切换到浅色模式。|我在这里做什么？|我让你用中文回答。|你还记得我的名字吗？先别说。|"
        "别告诉我叫什么名字。|你知道他叫什么名字吗？"
    ),
    "en": (
        "What's my name?|How should you address me?|Do you remember my name?|What language do I prefer?|"
        "What language should you reply in?|Which language did I ask you to use?|Do I prefer dark or light mode?|"
        "Do I prefer light or dark mode?|What do I usually do here?|What workflows have you learned in this app?|"
        "What is her name?|What is my name in that file?|Don't tell me my name.|What is my name? Do not say it.|"
        "What do I do here?|I prefer light mode.|I asked you to reply in English.|What should I do here?|"
        "Call me when you get back.|Don't answer what is my name."
    ),
}
SLOTS = ["name"] * 3 + ["language"] * 3 + ["appearance"] * 2 + ["routines"] * 2
VOICES = {"zh": ["Tingting", "Meijia"], "en": ["Samantha", "Daniel"]}


def direct(text, table):
    """Compare proposed intents only. Never connect to an app or execute a command."""
    intent = instant.match(text, app="Safari") or instant.named(text, table) or instant.label_request(text)
    # Match named_controls' comparison while retaining the resolved IDs, literal text and every app.
    return replace(intent, control_label=intent.control_label.casefold()) if intent and intent.control_label else intent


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


async def challenge(recognizer, args):
    """Replay 40 ms packets. Score direct actions or whole-utterance stops without acting."""
    bank = args.bank
    cases = json.loads(Path(f"tests/fixtures/voice-bench/{bank}.json").read_text())
    voices = {}
    for line in subprocess.check_output(["/usr/bin/say", "-v", "?"], text=True).splitlines():
        # Some names include a localized language suffix, e.g. Flo (Chinese ...).
        if "#" in line:
            name, locale = line.partition("#")[0].rsplit(None, 1)
            voices[f"{name.split()[0]}:{locale}"] = name.strip()
    failed = False
    for group, case in cases.items():
        lang = group.split("-")[-1]
        stt = recognizer.LocalTranscription(args.model, "" if args.auto else lang)
        phrases = cases[case.get("like", group)]
        requests = phrases["requests"]
        if bank == "stops":
            requests = dict.fromkeys(requests, True)
        if bank == "digits":
            words = cases[f"short-{lang}"]["words"]
            requests = {form.format(word): str(i) for form in requests for i, word in enumerate(words)}
        other = phrases.get("distractors", cases[f"short-{lang}"]["distractors"])
        runs = list(itertools.product(case["voices"], case["rates"]))
        if args.quick:
            runs = runs[:1]
        hits = wrong = false = wrong_site = 0
        for (name, rate), text in itertools.product(runs, [*requests, *other]):
            pcm = synthesize(voices.get(name, name), rate, text)
            early = EarlyTranscriber(stt, 24000)
            audio = bytearray()
            for i in range(0, len(pcm), 1920):
                chunk = pcm[i : i + 1920]
                audio.extend(chunk)
                early.feed(chunk, audio)
            raw = await early.take(final=True)
            heard = clean_transcript(raw if raw is not None else await stt.transcribe(pcm, 24000))
            if bank == "stops":
                found = is_stop(heard) or None
            elif bank == "sites":
                found = None
                if not is_stop(heard) and not instant.needs_restatement(heard):
                    try:
                        search = instant.site_search(heard)
                    except instant.InstantError:
                        search = None
                    if search:
                        url = urlsplit(search.text)
                        found = [url.hostname, parse_qsl(url.query)[0][1].lower()]
                        wrong_site += text in requests and found[0] != requests[text][0]
            elif bank == "settings":
                action = (
                    None
                    if is_stop(heard) or instant.needs_restatement(heard)
                    else instant.match(heard, settings=True, activate=True)
                )
                found = action.text if action and action.kind == "settings" else action
            else:
                intent = instant.match(heard, activate=True)
                if bank == "digits":
                    found = (intent.review_key or intent) if intent and intent.kind == "press" else None
                else:
                    found = intent.text if intent and intent.opens_app and not intent.also else intent
            expected = requests.get(text)
            if expected:
                hits += found == expected
                wrong += found is not None and found != expected
            else:
                false += found is not None
            if args.verbose and found != expected:
                print(name, rate, repr(text), "→", repr(heard), found)
        score = f"{hits}/{len(runs) * len(requests)}"
        errors = f"{false}/{len(runs) * len(other)}"
        if bank == "stops":
            print(f"{group} {score} stops, {errors} false stops")
        elif bank == "sites":
            print(
                f"{group} {score} exact, {wrong_site} wrong sites, {wrong - wrong_site} wrong terms, {errors} false reviews"
            )
            failed |= bool(wrong_site or false)
        elif bank == "digits":
            print(f"{group} {score} correct keys, {wrong} wrong, {errors} false key proposals")
            failed |= bool(wrong)
        else:
            print(f"{group} {score} correct, {wrong} wrong, {errors} false")
            failed |= bool(wrong or false)
    return int(failed)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("model", choices=local_speech.MODELS)
    ap.add_argument("--reference", action="store_true", help="Use the reviewed Freefall recognizer from PYTHONPATH")
    ap.add_argument("--auto", action="store_true", help="Omit the language hint")
    ap.add_argument("--quick", action="store_true", help="One voice and rate per language")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--memory", action="store_true", help="Test direct memory questions and false lookups")
    for option, bank, help_text in (
        ("interruptions", "stops", "Measure missed and false voice stops separately"),
        ("switches", "switches", "Score direct Mac app switches and false actions"),
        ("settings", "settings", "Score System Settings pages and false actions"),
        ("sites", "sites", "Score the host and term before browser search approval"),
        ("digits", "digits", "Score digit keys and false key proposals before review"),
    ):
        group.add_argument("--" + option, dest="bank", action="store_const", const=bank, help=help_text)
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
    if args.bank:
        return asyncio.run(challenge(recognizer, args))
    cases = QUESTIONS if args.memory else CASES
    samples = [
        (lang, voice, rate, i, text, synthesize(voice, rate, text))
        for lang, voices in VOICES.items()
        for voice in (voices[:1] if args.quick else voices)
        for rate in ([175] if args.quick else [155, 215])
        for i, text in enumerate(cases[lang].split("|"))
    ]
    start = time.perf_counter()
    model = recognizer.Model(args.model)
    print(
        f"{recognizer.__name__}, {args.model} load {time.perf_counter() - start:.3f}s, auto detection {args.auto}",
        flush=True,
    )
    model.transcribe(samples[0][-1], 24000, "" if args.auto else samples[0][0])
    failed = False
    for lang in cases:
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
            found = memory_question(output) if args.memory else direct(output, table)
            if i < (len(SLOTS) if args.memory else 16):
                target = SLOTS[i] if args.memory else direct(text, table)
                assert target is not None, text
                targets += 1
                hits += int(target == found)
                wrong += int(found is not None and target != found)
            else:
                if not args.memory and i < 18:
                    total_stops += 1
                    stops += int(is_stop(output))
                false_actions += int(found is not None)
        tail = sorted(times)[int(len(times) * 0.95) - 1]
        score = (
            f"memory {hits}/{targets} ({wrong} wrong), false lookups {false_actions}/{len(times) - targets}"
            if args.memory
            else f"stops {stops}/{total_stops}, direct {hits}/{targets} ({wrong} wrong), "
            f"stops/negatives triggering direct actions {false_actions}"
        )
        print(
            f"{lang} {exact}/{len(times)} exact, {score}, p50 {statistics.median(times):.1f} ms, p95 {tail:.1f} ms",
            flush=True,
        )
        failed |= bool(false_actions or wrong)
    if args.memory:
        return int(failed)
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
