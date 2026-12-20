"""Bounded, session-local retrieval over records already scoped by the Mac."""

import math
import re
import time
import unicodedata

from ..redact import private_text, retainable, secret_values

_WORDS = re.compile(r"\b(?:dark|light) mode\b|行事曆|[^\W_一-鿿]{2,}|(?=([一-鿿]{2}))")
_SKIP = frozenset(
    "to is in of by at on as an or be do go your me my our if all so we will would could should this has it "
    "the and for are you can please about open show find get use prefer like always that from "
    "what how with into want need tell help remember page again last previous check read search list look up mode "
    "lower raise increase decrease reduce higher down "
    "change adjust switch export set turn today tomorrow yesterday week month recent details saved latest "
    "monday tuesday wednesday thursday friday saturday sunday weekend "
    "where who which why when have had was did see new create make add another next current now "
    "give take explain summarize summarise review those these they them title save something anything just more "
    "一个 一下 这个 这次 我想 请把 请问 现在 帮忙 当前 如何 怎么 是否 可以 "
    "导出 匯出 调整 調整 屏幕 螢幕 "
    "打开 打開 请帮 查找 我喜 喜欢 我偏 偏好 我用 记住 我的 那个 上次 刚才 什么 "
    "搜索 搜尋 检查 檢查 整理 模式 色模 我叫 文字 内容 內容 文本 使用".split()
)
# Remove filler before taking adjacent pairs. Otherwise the last character
# of a polite request can join the first character of an unrelated subject.
_FILLER = re.compile(
    r"查看|[显顯]示|[上下本这這][周週月]|[周週]末|[今明昨]天(?![气氣])|怎[么麼][样樣]|[预預][报報]"
    r"|麻[烦煩]|[请請]?[帮幫]我|我想要?|[这這那][个個段条條次份些张張篇]|(?:查|看|找)一下"
    r"|(?:[周週]|星期|礼拜|禮拜)(?:[一二三四五六]|日(?![历曆])|天(?![气氣]))|(?:添加|新增)新?|的"
)
# A few bilingual Mac topics. Only whole terms are mapped, never action arguments.
_TOPICS = {
    alias: group[0]
    for group in (
        ("calendar", "calendars", "日历", "日曆", "行事曆"),
        ("caption", "captions", "subtitle", "subtitles", "字幕"),
        ("project", "projects", "项目", "項目", "專案"),
        ("weather", "天气", "天氣"),
        ("mail", "email", "emails", "邮件", "郵件"),
        ("reminder", "reminders", "提醒"),
        ("volume", "音量", "louder", "quieter"),
        ("brightness", "亮度", "brighter", "dimmer"),
        ("dark mode", "深色", "暗色"),
        ("light mode", "浅色", "淺色"),
        ("receipt", "receipts"),
        ("invoice", "invoices", "发票", "發票"),
        ("budget", "budgets", "预算", "預算"),
        ("shortcut", "shortcuts"),
        ("报表", "報表"),
    )
    for alias in group
}
# Give Chinese topics a boundary before forming pairs. "南京天气" and
# "北京天气" share a topic, but the accidental pair "京天" is not a place.
_HAN_TOPIC = re.compile("(" + "|".join(k for k in _TOPICS if not k.isascii()) + ")")
_SUBJECTS = frozenset(_TOPICS.values())
# Distinguish volume controls from storage and unrelated audio requests.
_NON_AUDIO = {"disk", "drive", "partition", "mount", "unmount", "storage", "statistics", "sales", "trading"}
_SOUND_WORDS = {"sound", "audio", "声音", "聲音"}
_LEVELS = _SOUND_WORDS | {"volume", "brightness"}
# A conflicting request has no usable terms and cannot stand for “do that”.
_AMBIGUOUS = frozenset()
_UP = re.compile(
    r"\b(?:increase|raise|higher|louder|brighter|(?<!look )up)\b|[调調开開][大高]|[提升]高|上[调調]|增大|[大高响響]一?[点點些]"
)
_DOWN = re.compile(
    r"\b(?:decrease|reduce|lower|quieter|dimmer|down)\b|[调調开開][小低]|降低|下[调調]|[减減]小|[小低轻輕]一?[点點些]"
)
_SOUND_TARGET = re.compile(
    r"(?:(?:(?:can|could|would) you )?(?:please )?(?:(?:turn|make) )?(?:(?:my|the|system) ){0,2}(?:audio|sound)(?: level| a bit)?"
    r"|[请請]?(?:稍微)?把? *(?:系[统統])?[声聲]音 *[再要]? *一?[点點些]?[儿兒]?(?:好[吗嗎])?)"
)
# These requests often carry a place or project as a second keyword.
_SPECIFIC = {"weather", "calendar", "budget", "invoice", "project"}
# Keep repetitions distinct from questions asking for an explanation.
_REPEAT = re.compile(
    r"(?:(?:please|can you|could you) )?(?:again|do (?:it|that) (?:again|one more time)|repeat(?: it| that)?"
    r"|same as last time|continue)(?:,? please)?|(?:[请請]|麻[烦煩])?(?:再[来來做]一[次遍]"
    r"|重[复複](?:上次|[刚剛]才的操作)|繼續|继续|照上次做|和[刚剛]才一[样樣])",
    re.I,
)
_FOLLOW = re.compile(
    r"^(?:and (?:then|after that)|(?:then )?what(?:(?:['’]s| is)(?: the)?| (?:do|should) i do)? next(?: step)?"
    r"|what about that|what did you (?:do|say) just now|how did you do (?:it|that)"
    r"|(?:can|could) you (?:elaborate|show me how to do that)|(?:然后|然後|接下[来來]|下一步|那?之[后後])"
    r"(?:呢|(?:[该該]|应该|應該)?怎[么麼][办辦做])|(?:上一[条條]|[我你][刚剛]才都?)[说說]了?(?:什[么麼]|啥)"
    r"|(?:[请請]|能|可以)?(?:再|更)?(?:[详詳][细細]地?|展[开開])?(?:([说說讲講])一(?:[下遍次]|\1)|解[释釋]一下)"
    r"[吗嗎]?)[.。!！?？]*$"
    r"|\b(?:(?:say|show) (?:it|that) again|(?:make|explain|summarize|translate|edit|repeat) (?:it|that|those|them))\b"
    r"|[刚剛]才的|上次的",
    re.I,
)
# Only a known language can apply across topics. Match MemoryStore.replyLanguage.
_LANGUAGE = re.compile(
    r"^((please )?(always )?(reply|respond|answer)|i prefer (replies|answers|responses)) in "
    r"(english|spanish|french|german|portuguese|arabic|hindi|japanese|korean|russian|italian|dutch|polish|"
    r"turkish|ukrainian|mandarin|cantonese|((simplified|traditional) )?chinese)$"
    r"|^([请請]?(以[后後]|[总總]是|默认|預設)?[请請]?|我(更?喜[欢歡]|偏好)你?)用"
    r"((简体|簡體|繁体|繁體)?中文|普通[话話]|[粤粵][语語]|廣東話|广东话|[英法德日中俄韩韓][语語文]|"
    r"西班牙[语語文]|葡萄牙[语語文])(回答|回[复覆])我?$",
    re.I,
)
_NAME_LEAD = re.compile(
    r"^(my name is |(please )?call me (?!(a|an|later|back|today|tomorrow|tonight|next|this|when|at|on|in|after|"
    r"now|if|again|before|during|soon|once|to|about|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b)"
    r"|[请請]?叫我|我的名字是)",
    re.I,
)
_NAME = re.compile(
    _NAME_LEAD.pattern
    + r"(?!\s*((what|who|not)\b|什[么麼]|啥|[谁誰]|去|[记記]得))(?!.*(\b(and|then|or|but|at|when|open|send|click|search)\b|然[后後]|"
    r"不是|起床|[买買]菜|吃[饭飯]|[今明]天|明早|[开開][会會]|提醒|[帮幫]我|打[开開]|[点點][钟鐘]))"
    r"(?!(?:\S+ ){4})[^\d.,，。?？!！:：;；、]+(?<![吗嗎呢])$",
    re.I,
)
# Only an explicit question. "Don't use my name" and "我叫了辆车"
# must not put a saved name in a model request.
_ASK_NAME = re.compile(
    r"(?:(?:what(?:'s| is| was) my name|(?:what|how) (?:do|should|will|would) you (?:call|address) me"
    r"|what name do i go by|do you (?:know|remember|recall) my name|(?:(?:please|can you|could you) )?tell me my name)"
    r"|[请請]?告[诉訴]我我的名字|(?:[请請][问問]|[现現]在|[请請]?告[诉訴]我)?(?:你?[还還]?(?:知道|[记記]得)我的名字"
    r"|(?:你?[还還]?(?:知道|[记記]得))?(?:我叫(?:什[么麼]|啥)(?:名字)?|我的名字[是叫]\s*(?:什[么麼]|啥|[谁誰]))"
    r"|你?(?:应该|應該)?怎[么麼][称稱]呼我|你叫我什[么麼])[呢吗嗎]?)[.!。！?？]*",
    re.I,
)
_NAME_REFERENCE = re.compile(r"\bmy name\b|我的名字|我叫(?:什[么麼]|啥)|怎[么麼][称稱]呼我", re.I)
_CHANGE = re.compile(
    r"^(?:please )?(?:remember\b|forget\b|(?:do not|don['’]t|never)\b|i (?:prefer|like|always|never|use)\b"
    r"|(?:[请請]|麻[烦煩])?(?:记住|記住|忘记|忘記|别|別|不[要必用]|勿)|我(?:更?喜欢|更?喜歡|习惯|习慣|偏好|常用))",
    re.I,
)


_ASK_LANGUAGE = re.compile(
    r"(?:what|which) language (?:did i ask you to (?:use|reply in|answer in|respond in)|do i prefer"
    r"|should you (?:use|reply in|answer in|respond in))|what(?:'s| is) my preferred (?:reply )?language"
    r"|(?:我(?:想?[让讓]|[请請]|希望)你|你(?:[应應][该該])?)用(?:什[么麼]|哪[种種])[语語]言?(?:回答|回[复覆])我?"
    r"|我(?:偏好|喜[欢歡])用?(?:什[么麼]|哪[种種])[语語]言(?:回答|回[复覆])?"
)
_ASK_APPEARANCE = re.compile(
    r"do i prefer (?:dark or light|light or dark) mode|what(?:'s| is) my (?:saved )?appearance preference"
    r"|我(?:更?喜[欢歡]|偏好)(?:深色(?:模式)?[还還]是[浅淺]色|[浅淺]色(?:模式)?[还還]是深色)模式"
)


_HERE = r"(?:[这這][个個][应應]用[里裡中]?|[这這][里裡])"
_OFTEN = r"(?:平[时時]|通常|[经經]常|常)"
_ASK_ROUTINES = re.compile(
    r"what do i (?:usually|often) do (?:here|in this app)"
    r"|what (?:steps|workflows|routines) (?:do i repeat|have you learned) (?:here|in this app)"
    rf"|我(?:在{_HERE}{_OFTEN}|{_OFTEN}在{_HERE})做什[么麼]|我在{_HERE}有哪些常用流程"
)


def memory_question(text):
    """Recognize a complete request for one read-only memory card."""
    if not isinstance(text, str) or len(text) > 128:
        return None
    q = " ".join(text.lower().split()).replace("’", "'").rstrip(".!。！?？")
    if _ASK_NAME.fullmatch(q):
        return "name"
    if _ASK_LANGUAGE.fullmatch(q):
        return "language"
    if _ASK_APPEARANCE.fullmatch(q):
        return "appearance"
    if _ASK_ROUTINES.fullmatch(q):
        return "routines"
    return None


def proposed_name(text):
    """Return only a complete name statement from the current request."""
    if not isinstance(text, str) or len(text) > 200:
        return None
    statement = re.sub(
        r"^(?:(?:please )?remember(?: that)?[ :]+|[请請]?[记記]住[ ，,:：]*)", "", " ".join(text.split()), flags=re.I
    )
    if _slot(statement) != "name":
        return None
    if not retainable(text):
        raise ValueError("private name statement")
    return statement


def is_repeat(text):
    return bool(_REPEAT.fullmatch(text.strip().rstrip(".。!！?？")))


def _terms(text):
    text = text.casefold()
    if not text.isascii():
        text = " ".join(_HAN_TOPIC.split(_FILLER.sub(" ", text)))
    words = {m[1] or m[0] for m in _WORDS.finditer(text)} - _SKIP
    if "weather" in words:
        words.difference_update(("forecast", "report"))
    words = {_TOPICS.get(w, w) for w in words}
    if "volume" in words and (not words.isdisjoint(_NON_AUDIO) or re.search(r"\bvolume\s+of\b", text)):
        words.remove("volume")
    if not words.isdisjoint(_LEVELS):
        higher, lower = _UP.search(text), _DOWN.search(text)
        if (higher and lower) or re.search(r"\b(?:not|don['’]?t|never)\b|不[要必用]|[别別勿]", text):
            return _AMBIGUOUS
        if higher or lower:
            direction = "↑" if higher else "↓"
            if not words.isdisjoint(_SOUND_WORDS):
                # Only treat sound as volume when the remaining words identify that control.
                rest = (_UP if higher else _DOWN).sub(" ", text.rstrip(".。!！?？"))
                return {"volume", direction} if _SOUND_TARGET.fullmatch(" ".join(rest.split())) else _AMBIGUOUS
            words.add(direction)
    return words


def _slot(text):
    text = text.rstrip(".!。！")
    if _NAME.match(text):
        return "name"
    if _LANGUAGE.match(text):
        return "language"
    return None


def _mentions_name(text):
    return _NAME_REFERENCE.search(text) or _ASK_NAME.fullmatch(text)


def _statement(text):
    return (
        _CHANGE.match(text)
        or (_NAME_LEAD.match(text) and not _ASK_NAME.fullmatch(text))
        or _LANGUAGE.match(text.rstrip(".!。！"))
    )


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
        self.task_terms = {}  # references into this snapshot only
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
                deadline = expiry[row] if row < len(expiry) else math.inf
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
                    tag = _slot(text) or "preference"
                    # An ambiguous name from an older file must not become a keyword match.
                    if tag == "preference" and (_NAME_LEAD.match(text) or _mentions_name(text)):
                        continue
                    self.preferences.append(text)
                elif _mentions_name(text) or _statement(text):
                    continue
                terms = _terms(text)
                self.index.append((tag, position, text, terms, deadline))
                if tag == "task":
                    self.task_terms[text] = terms
        if "expires" in data and row != len(expiry):
            raise ValueError("missing or extra memory expiry")

    def select(self, query, history, *, interrupted=False):
        """Preview the text and conversation rows without retaining an answer."""
        return self.lookup(query, history, interrupted=interrupted)[:2]

    def lookup(self, query, history, *, interrupted=False):
        """Report the earliest expiry among the records actually sent to the planner."""
        q = (query or "").strip()
        if not q or len(q) > 2000 or _statement(q) or private_text(unicodedata.normalize("NFKC", q)):
            return "", [], math.inf
        asks_name = bool(_ASK_NAME.fullmatch(q))
        if not asks_name and _NAME_REFERENCE.search(q):
            return "", [], math.inf
        repeat = is_repeat(q)
        words = set() if asks_name or repeat else _terms(q)
        # The subject of "a report of disk usage" matters more than
        # "report". A generic head alone must not pull in another topic.
        if len(words) > 1 and " of " in q.lower():
            words -= set(re.findall(r"\b(report|summary|list|status|title|name) of\b", q.lower()))
        # A request may appear in both sources. Prefer its latest actual
        # answer and compare topics before applying either result limit.
        subjects = words & _SUBJECTS
        opposite = "↓" if "↑" in words else "↑" if "↓" in words else None
        prior, matches = {}, {}

        def match(key, terms):
            shared = words & terms
            # A broad topic can match details. A narrower query should not add a new topic.
            if subjects and (shared.isdisjoint(subjects) or (subjects < words and not (terms & _SUBJECTS) <= subjects)):
                return 0
            if opposite in terms:
                return 0
            # Two different places or projects sharing only the category
            # are a poor match, even when only one old task is available.
            if shared == subjects and shared < words and shared < terms and not subjects.isdisjoint(_SPECIFIC):
                return 0
            matches[key] = shared
            return len(shared)

        previous = None
        for row in reversed(history) if not asks_name else ():
            title = row[0]
            terms = self.task_terms.get(title)
            if not row[2] or (terms is None and not is_subject(row)):
                continue
            previous = previous or row
            if not words:
                break
            if terms is None:
                terms = _terms(title)
            if not words.isdisjoint(terms) and match(key := title.casefold(), terms):
                prior.setdefault(key, row)
        if repeat or _FOLLOW.search(q):
            if interrupted or (history and _mentions_name(history[-1][0])):
                return "", [], math.inf
            if not prior and previous and not subjects and words is not _AMBIGUOUS:
                prior[previous[0].casefold()] = previous
        seen = {q.casefold(), *prior}
        ranked = []
        now = time.time()
        for tag, age, text, terms, deadline in self.index:
            if now >= deadline or (key := text.casefold()) in seen:
                continue
            if tag == "preference" and opposite:
                continue  # An explicit direction supersedes defaults.
            if tag == "language":
                score = 20
            elif tag == "name":
                score = 10 if asks_name else 0
            elif repeat and tag == "task" and not prior and age == 1:
                score = 1
            elif words.isdisjoint(terms):
                continue
            else:
                score = match(key, terms) if tag == "task" else len(words & terms)
            if score and tag == "preference" and subjects:
                # A general tool preference can still match in full, e.g. “I use Safari”.
                details = _terms(key)
                if subjects.isdisjoint(details) and not details <= words:
                    continue
            if score:
                ranked.append((score, tag != "task", -age, text, deadline))
                seen.add(key)
        # If both city and weather match, omit requests matching only
        # weather. Independent topics and general preferences still apply.
        if len(matches) > 1 and len(words) > 1:
            strong = [m for m in matches.values() if len(m) > 1]
            weak = {key for key, m in matches.items() if any(m < other for other in strong)}
            for key in weak:
                prior.pop(key, None)
            ranked = [r for r in ranked if r[1] or r[3].casefold() not in weak]
        lines = []
        expires = math.inf
        for _, pref, _, text, deadline in sorted(ranked, reverse=True)[:3]:
            expires = min(expires, deadline)
            lines.append(("Preference: " if pref else "Earlier request: ") + text)
        return "\n".join(lines), list(prior.values())[:2][::-1], expires
