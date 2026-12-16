"""Bounded, session-local retrieval over records already scoped by the Mac."""

import re
import unicodedata

from ..redact import redact

_PRIVATE = re.compile(
    r"\b(?:type|paste|dictate|otp|pin)\b|password|passcode|api[ _-]?key|secret|token|verification code|bearer "
    r"|密码|验证码|口令|密钥|令牌|银行卡|身份证|私钥|助记词|输入|粘贴|听写|sk-proj-|github_pat_|ghp_"
    r"|(?<!\d)(?:\d[ -]?){13,19}(?!\d)",
    re.I,
)
_BIDI = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def retainable(text):
    """Do not promote credentials or dictation into subsequent turns."""
    normalized = unicodedata.normalize("NFKC", text)
    return not (_PRIVATE.search(normalized) or _BIDI.search(normalized)) and redact(normalized) == normalized


_WORDS = re.compile(r"[^\W_一-鿿]{2,}|(?=([一-鿿]{2}))")
_SKIP = frozenset(
    "to is in of by at on as an or be do go your me my our if all so we will would could should this has it "
    "the and for are you can please about open show find get use prefer like always that this from my me "
    "what how with into want need tell help remember page again last previous "
    "一个 一下 这个 这次 我想 请把 请问 现在 今天 帮忙 当前 如何 怎么 是否 可以 "
    "打开 请帮 帮我 查找 显示 我喜 喜欢 我偏 偏好 我用 记住 我的 这个 那个 上次 刚才 什么".split()
)
_CONTINUE = re.compile(
    r"\b(it|that|those|again|previous|last time|continue|another|same)\b|刚才|上次|继续|之前|再来|那个|同样", re.I
)
_LANGUAGE = re.compile(r"^(?:always )?(?:reply|respond) in |^(以后|请|总是|默认)?用.{1,12}(回答|回复)[。！.]?$", re.I)
_NAME = re.compile(r"^(?:call me |my name is |叫我|请叫我|我的名字是)", re.I)
_ASK_NAME = re.compile(r"\bmy name\b|\bcall me\b|我叫|我的名字|怎么称呼", re.I)


def _terms(text):
    return {m[1] or m[0] for m in _WORDS.finditer(text.casefold())} - _SKIP


class Recall:
    """Build tiny lexical indexes on change. A miss costs no prompt tokens."""

    def __init__(self, data):
        if set(data) != {"preferences", "tasks"}:
            raise ValueError("invalid memory")
        remaining = 1500
        self.preferences = data["preferences"]
        self.index = []
        for kind in ("preferences", "tasks"):
            lines = data[kind]
            if not isinstance(lines, list) or len(lines) > 12:
                raise ValueError("invalid memory")
            for i, text in enumerate(lines):
                if (
                    not isinstance(text, str)
                    or not text.strip()
                    or len(text) > min(remaining, 200)
                    or not text.replace("\u200d", "").isprintable()
                ):
                    raise ValueError("invalid memory entry")
                remaining -= len(text)
                if not retainable(text):
                    continue
                self.index.append((kind == "preferences", i, text, _terms(text)))

    def select(self, query, history):
        """Scope is already fixed. Limit follow-ups to two matching turns."""
        if not query:
            return "", []
        q = query[:2000]
        words = _terms(q)
        follow = bool(_CONTINUE.search(q)) and not q.casefold().startswith(("remember ", "记住", "请记住"))
        previous = [h for h in history if h[2]]
        prior = [h for h in previous if words & _terms(h[0])][-2:]
        if follow and not prior:
            prior = previous[-1:]
        seen = {q.casefold(), *(item[0].casefold() for item in prior)}
        ranked = []
        for pref, age, text, terms in self.index:
            if text.casefold() in seen:
                continue
            score = len(words & terms)
            if pref and _LANGUAGE.match(text):
                score = 20
            if pref and _NAME.match(text):
                score = 10 if _ASK_NAME.search(q) else 0
            if score or (follow and not pref and not prior and age == 0):
                ranked.append((score, pref, -age, text))
        lines = []
        for _, pref, _, text in sorted(ranked, reverse=True)[:3]:
            lines.append(("Preference: " if pref else "Earlier request: ") + text)
        return "\n".join(lines), prior
