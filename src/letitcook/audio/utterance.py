"""What a push-to-talk recording asks for, before anything is planned.

  heard_speech(pcm, rate)   False for silence: nothing is transcribed (or sent
                            to a cloud speech service) for a recording without
                            a single loud enough moment
  clean_transcript(text)    drops the non-speech tags speech-to-text writes for
                            noise ("[BLANK_AUDIO]", "(coughing)", "[gunshot]", "♪")
  is_stop(text)             True when the whole utterance is a stop word
                            ("stop", "arrête", "توقف" ...): the session stops
                            the running task instead of starting a new one

Stop words are whole utterances only, so "stop the timer" stays a task.
"""

from __future__ import annotations

import re
import unicodedata

from .vad import rms_dbfs

# Mac push-to-talk uses mono PCM16 for up to two minutes.
TALK_RATE = 24_000
MAX_TALK_S = 120
MAX_TALK_BYTES = TALK_RATE * 2 * MAX_TALK_S

# Quieter than this in every 30 ms window: digital or near silence. Far below
# speech from any microphone (about -40 to -15 dBFS), so a quiet speaker
# still gets through; a noisy room does too and is left to the transcript check.
SILENCE_DBFS = -55.0


def window_bytes(rate: int) -> int:
    return max(1, int(rate * 0.03)) * 2


def heard_speech(pcm: bytes, rate: int) -> bool:
    step = window_bytes(rate)
    return any(rms_dbfs(pcm[i : i + step]) > SILENCE_DBFS for i in range(0, len(pcm), step))


# [BLANK_AUDIO], [ Silence ], (coughs), (music), *laughs*, ♪ ... ♪
_TAGS = re.compile(r"\[[^\[\]]*\]|\([^()]*\)|\*[^*]*\*|[♪♫]+")
_NOISE = re.compile(
    r"blank[ _]audio|silence|music|noise|cough(?:ing|s)?|laugh(?:ter|s|ing)?|applause|静音|音乐|音樂", re.I
)


def clean_transcript(text: str) -> str:
    """Ignore tag-only audio without turning “stop (the timer)” into “stop”."""
    text = (text or "").strip()
    if not any(ch.isalnum() for ch in _TAGS.sub("", text)):
        return ""
    quoted = re.search(r"""["'“‘「].*["'”’」]""", text, re.S)

    def noise(m):
        if quoted and quoted.start() <= m.start() < quoted.end():
            return m[0]
        tag = m[0]
        return " " if tag[0] in "♪♫" or _NOISE.fullmatch(tag[1:-1].strip()) else tag

    words = _TAGS.sub(noise, text)
    return words.strip() if quoted else " ".join(words.split())


def _norm(text: str) -> str:
    """Lower case, no punctuation except ' and -, no combining marks (Arabic
    short vowels, decomposed accents), single spaces."""
    s = unicodedata.normalize("NFD", text.replace("’", "'").lower())
    s = "".join(
        " " if unicodedata.category(ch)[0] == "P" and ch not in "'-" else ch
        for ch in s
        if unicodedata.category(ch) != "Mn"
    )
    return " ".join(s.split()).strip(" '-")


# Keep each phrase literal. A stop must account for the whole transcript,
# including any repetitions, so "stop the timer" and "don't stop" stay tasks.
_STOP_WORDS = (
    "stop|stop it|stop now|stop right now|stop immediately|stop that|stop this task|stop the current task|"
    "stop what you're doing|stop what you are doing|cancel|cancel that|cancel it|cancel now|cancel this task|"
    "cancel the current task|abort|halt|never mind|nevermind|freeze|"
    "arrête|arrêtez|arrête-toi|arrête toi|arrête ça|stoppe|annule|annuler|"
    "para|pare|detente|alto|cancela|basta|parar|stopp|abbrechen|aufhören|hör auf|"
    "توقف|وقف|قف|أوقف|كفى|إلغاء|ألغ|रुको|बंद करो|रुक जाओ|"
    "止めて|やめて|ストップ|止まれ|멈춰|그만|정지|стоп|остановись|хватит|отмена"
)
_LITERAL = "|".join(re.escape(_norm(w)) for w in _STOP_WORDS.split("|"))
# A short “停一下” can be a clipped “停一下音乐”. Require a qualifier for this form.
_CHINESE = (
    r"(?:[请請]先?|先)停一下|[请請]?(?:先|[马馬]上|立即)?"
    r"(?:停(?:止操作|下|一停)?|[别別][动動]|(?:停止|取消)(?:当前任务|當前任務)?)"
)
_POLITE = r"hey|ok|okay|please|let it cook|letitcook|s'il te plait|por favor|bitte|من فضلك"
# Match the whole instruction, never just the final "stop" in "don't stop".
# “等一下取消” can mean cancel later. Accept “等一下取消当前任务” and standalone “取消”.
_STOP = re.compile(
    rf"(?:(?:{_POLITE}|wait(?: a (?:second|moment))?|hold on|hang on) )*+(?:等(?:等|一下|一等) ?(?!取消(?: |$)))?"
    rf"(?P<stop>{_LITERAL}|{_CHINESE})(?: (?P=stop)){{0,2}}(?: (?:{_POLITE}))*+"
)
_HAN_GAP = re.compile(r"(?<=[\u4e00-\u9fff]) (?=[\u4e00-\u9fff])")


def is_stop(text: str, *, typed=False) -> bool:
    # A typed request has no recognition tags. Quoted words and lists stay literal.
    if not text or typed and (len(text) > 160 or not text[0].isalpha() or not text.isprintable()):
        return False
    s = _norm(clean_transcript(text) if not typed and _TAGS.search(text) else text)
    # Recognizers can insert spaces or commas between individual Chinese characters.
    return bool(_STOP.fullmatch(s) or (not s.isascii() and " " in s and _STOP.fullmatch(_HAN_GAP.sub("", s))))
