"""Bounded, session-local retrieval over records already scoped by the Mac."""

import re
import time

from ..redact import retainable, secret_values

_WORDS = re.compile(r"行事曆|[^\W_一-鿿]{2,}|(?=([一-鿿]{2}))")
_SKIP = frozenset(
    "to is in of by at on as an or be do go your me my our if all so we will would could should this has it "
    "the and for are you can please about open show find get use prefer like always that from "
    "what how with into want need tell help remember page again last previous check read search list look up mode "
    "一个 一下 这个 这次 我想 请把 请问 现在 今天 帮忙 当前 如何 怎么 是否 可以 "
    "打开 打開 请帮 帮我 查找 显示 我喜 喜欢 我偏 偏好 我用 记住 我的 那个 上次 刚才 什么 "
    "搜索 搜尋 查看 检查 檢查 整理 模式 色模".split()
)
# A few bilingual Mac topics. Only whole terms are mapped, never action arguments.
_TOPICS = {
    alias: group[0]
    for group in (
        ("calendar", "calendars", "日历", "日曆", "行事曆"),
        ("caption", "captions", "subtitle", "subtitles", "字幕"),
        ("weather", "天气", "天氣"),
        ("mail", "email", "emails", "邮件", "郵件"),
        ("reminder", "reminders", "提醒"),
        ("volume", "音量"),
        ("brightness", "亮度"),
    )
    for alias in group
}
_REPEAT = re.compile(
    r"^(?:please )?(?:again|do (?:it|that) again|repeat(?: it| that)?|same as last time|continue"
    r"|再来一次|再來一次|重复上次|繼續|继续|照上次做)[.。!！?？]*$",
    re.I,
)
_FOLLOW = re.compile(
    r"^(?:and then|what next|what(?:'s| is) next|然后呢|然後呢|接下[来來]呢|下一步呢)[.。!！?？]*$"
    r"|\b(?:make|explain|summarize|translate|edit|repeat) (?:it|that|those|them)\b|刚才的|剛才的|上次的",
    re.I,
)
# Only a known language can apply across topics. Match MemoryStore.replyLanguage.
_LANGUAGE = re.compile(
    r"^(always )?(reply|respond|answer) in (english|spanish|french|german|portuguese|arabic|hindi|japanese|korean|"
    r"russian|italian|dutch|polish|turkish|ukrainian|mandarin|cantonese|((simplified|traditional) )?chinese)[.!。！]?$"
    r"|^(以后|以後|请|請|总是|總是|默认|預設)?用((简体|簡體|繁体|繁體)?中文|普通[话話]|[粤粵][语語]|廣東話|广东话|"
    r"[英法德日中俄韩韓][语語文]|西班牙[语語文]|葡萄牙[语語文])(回答|回复|回覆)[。！.!]?$",
    re.I,
)
_NAME = re.compile(r"^(?:call me |my name is |[请請]?叫我|我的名字是)", re.I)
_ASK_NAME = re.compile(
    r"\bmy name\b|\b(?:what|how) (?:do|should|will|would) you call me\b|我叫|我的名字|怎么称呼|怎麼稱呼", re.I
)
_CHANGE = re.compile(
    r"^(?:please )?(?:remember\b|forget\b|(?:do not|don['’]t|never) remember\b|i (?:prefer|like|always|never|use)\b"
    r"|[请請]?(?:记住|記住|忘记|忘記|别记|別記|不要记|不要記)|我(?:更?喜欢|更?喜歡|习惯|习慣|偏好|常用))",
    re.I,
)


def _terms(text):
    words = {m[1] or m[0] for m in _WORDS.finditer(text.casefold())} - _SKIP
    return {_TOPICS.get(w, w) for w in words}


def _statement(text):
    return _CHANGE.match(text) or _LANGUAGE.match(text) or _NAME.match(text)


class Recall:
    """Build tiny lexical indexes on change. A miss costs no prompt tokens."""

    def __init__(self, data):
        if set(data) - {"expires"} != {"preferences", "tasks"}:
            raise ValueError("invalid memory")
        remaining = 1500
        self.preferences = []
        self.index = []
        expiry = data.get("expires", [])
        if (
            not isinstance(expiry, list)
            or len(expiry) > 24
            or any(type(t) is not int or not 0 <= t < 2**53 for t in expiry)
        ):
            raise ValueError("invalid memory expiry")
        row = 0
        secrets = None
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
                deadline = expiry[row] if row < len(expiry) else float("inf")
                row += 1
                if secrets is None:
                    secrets = secret_values()
                if not retainable(text, secrets=secrets):
                    continue
                tag = "task"
                if kind == "preferences":
                    self.preferences.append(text)
                    tag = "name" if _NAME.match(text) else "language" if _LANGUAGE.match(text) else "preference"
                self.index.append((tag, i, text, _terms(text), deadline))
        if "expires" in data and row != len(expiry):
            raise ValueError("missing or extra memory expiry")

    def select(self, query, history):
        """Limit follow-ups to two user turns. Corrections stand on their own."""
        q = (query or "")[:2000].strip()
        if not q or _statement(q):
            return "", []
        words = _terms(q)
        repeat = bool(_REPEAT.fullmatch(q))
        asks_name = bool(_ASK_NAME.search(q))
        previous = [h for h in history if h[2] and not _statement(h[0]) and (asks_name or not _ASK_NAME.search(h[0]))]
        prior = [h for h in previous if words & _terms(h[0])][-2:]
        if repeat or (not prior and _FOLLOW.search(q)):
            prior = previous[-1:]
        seen = {q.casefold(), *(item[0].casefold() for item in prior)}
        ranked = []
        now = time.time()
        for tag, age, text, terms, deadline in self.index:
            if now >= deadline or text.casefold() in seen:
                continue
            score = len(words & terms)
            if asks_name and tag == "task":
                continue
            if tag == "language":
                score = 20
            if tag == "name":
                score = 10 if asks_name else 0
            if score or (repeat and tag == "task" and not prior and age == 0):
                ranked.append((score, tag != "task", -age, text))
        lines = []
        for _, pref, _, text in sorted(ranked, reverse=True)[:3]:
            lines.append(("Preference: " if pref else "Earlier request: ") + text)
        return "\n".join(lines), prior
