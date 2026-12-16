"""Bounded, session-local retrieval over records already scoped by the Mac."""

import re
import time

from ..redact import retainable, secret_values

_WORDS = re.compile(r"\b(?:dark|light) mode\b|行事曆|[^\W_一-鿿]{2,}|(?=([一-鿿]{2}))")
_SKIP = frozenset(
    "to is in of by at on as an or be do go your me my our if all so we will would could should this has it "
    "the and for are you can please about open show find get use prefer like always that from "
    "what how with into want need tell help remember page again last previous check read search list look up mode "
    "change adjust switch export set turn today tomorrow week month "
    "一个 一下 这个 这次 我想 请把 请问 现在 今天 帮忙 当前 如何 怎么 是否 可以 "
    "导出 匯出 调整 調整 上周 本周 下周 这周 上週 本週 下週 這週 上月 本月 下月 屏幕 螢幕 "
    "打开 打開 请帮 帮我 查找 显示 我喜 喜欢 我偏 偏好 我用 记住 我的 那个 上次 刚才 什么 "
    "搜索 搜尋 查看 检查 檢查 整理 模式 色模 我叫".split()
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
        ("dark mode", "深色", "暗色"),
        ("light mode", "浅色", "淺色"),
        ("receipt", "receipts"),
        ("报表", "報表"),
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
_NAME = re.compile(
    r"^(my name is (?!(what|who)\b)|call me (?!(a|an|later|back|tomorrow|tonight|when|at|on|in|after|now|if)\b)"
    r"|[请請]?叫我(?!起床)|我的名字是(?!\s*(什[么麼]|啥|[谁誰])))[^?？]+(?<![吗嗎呢])$",
    re.I,
)
# Only an explicit question. "Don't use my name" and "我叫了辆车"
# must not put a saved name in a model request.
_ASK_NAME = re.compile(
    r"(?:(?:what(?:'s| is| was) my name|(?:what|how) (?:do|should|will|would) you (?:call|address) me"
    r"|what name do i go by|do you (?:know|remember) my name|(?:(?:please|can you|could you) )?tell me my name)"
    r"|(?:[请請][问問])?(?:你(?:[还還]?(?:知道|记得|記得)|应该|應該)?)?(?:我叫(?:什[么麼]|啥)(?:名字)?"
    r"|我的名字(?:是\s*(?:什[么麼]|啥|[谁誰]))?|怎[么麼][称稱]呼我)[呢吗嗎]?)[.!。！?？]*",
    re.I,
)
_NAME_REFERENCE = re.compile(r"\bmy name\b|我的名字|我叫(?:什[么麼]|啥)|怎[么麼][称稱]呼我", re.I)
_CHANGE = re.compile(
    r"^(?:please )?(?:remember\b|forget\b|(?:do not|don['’]t|never) remember\b|i (?:prefer|like|always|never|use)\b"
    r"|[请請]?(?:记住|記住|忘记|忘記|别记|別記|不要记|不要記)|我(?:更?喜欢|更?喜歡|习惯|习慣|偏好|常用))",
    re.I,
)


def is_repeat(text):
    return bool(_REPEAT.fullmatch(text.strip()))


def _terms(text):
    words = {m[1] or m[0] for m in _WORDS.finditer(text.casefold())} - _SKIP
    return {_TOPICS.get(w, w) for w in words}


def _slot(text):
    if _NAME.match(text.rstrip(".!。！")):
        return "name"
    if _LANGUAGE.match(text):
        return "language"
    return None


def _mentions_name(text):
    return _NAME_REFERENCE.search(text) or _ASK_NAME.fullmatch(text)


def _statement(text):
    return _CHANGE.match(text) or _slot(text)


def is_subject(turn):
    text, _, user = turn
    return user and not is_repeat(text) and not _statement(text) and not _mentions_name(text)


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
            position = 0
            for text in lines:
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
                # The Mac can save "again" as the current request before
                # planning. It has no independent subject to repeat.
                if kind == "tasks" and is_repeat(text):
                    continue
                position += 1
                if secrets is None:
                    secrets = secret_values()
                if not retainable(text, secrets=secrets):
                    continue
                tag = "task"
                if kind == "preferences":
                    self.preferences.append(text)
                    tag = _slot(text) or "preference"
                elif _mentions_name(text) or _slot(text) == "name":
                    continue
                self.index.append((tag, position, text, _terms(text), deadline))
        if "expires" in data and row != len(expiry):
            raise ValueError("missing or extra memory expiry")

    def select(self, query, history, *, interrupted=False):
        """Limit follow-ups to two user turns. Corrections stand on their own."""
        q = (query or "")[:2000].strip()
        if not q or _statement(q):
            return "", []
        asks_name = bool(_ASK_NAME.fullmatch(q))
        if not asks_name and _NAME_REFERENCE.search(q):
            return "", []
        repeat = is_repeat(q)
        words = set() if asks_name or repeat else _terms(q)
        # The subject of "a report of disk usage" matters more than
        # "report". A generic head alone must not pull in another topic.
        if len(words) > 1 and " of " in q.lower():
            words -= set(re.findall(r"\b(report|volume|summary|list|status|title|name) of\b", q.lower()))
        previous = [] if asks_name else [h for h in history if is_subject(h)]
        prior = [h for h in previous if words and words & _terms(h[0])][-2:]
        if repeat or _FOLLOW.search(q):
            if interrupted or (history and _mentions_name(history[-1][0])):
                return "", []
            prior = prior or previous[-1:]
        seen = {q.casefold(), *(item[0].casefold() for item in prior)}
        ranked = []
        now = time.time()
        for tag, age, text, terms, deadline in self.index:
            if now >= deadline or text.casefold() in seen:
                continue
            score = len(words & terms)
            if tag == "language":
                score = 20
            if tag == "name":
                score = 10 if asks_name else 0
            if score or (repeat and tag == "task" and not prior and age == 1):
                ranked.append((score, tag != "task", -age, text))
        lines = []
        for _, pref, _, text in sorted(ranked, reverse=True)[:3]:
            lines.append(("Preference: " if pref else "Earlier request: ") + text)
        return "\n".join(lines), prior
