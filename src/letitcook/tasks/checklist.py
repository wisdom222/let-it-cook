"""Recognize independent written requests without splitting instructions, quoted text or speech."""

import re
from dataclasses import dataclass
from itertools import chain

from ..capture.ring import InputMark
from ..commands import MAX_TYPE_CHARS


@dataclass(slots=True)
class Progress:
    total: int
    scope: tuple
    index: int = 0
    sent: bool = False
    mark: InputMark | None = None

    @property
    def label(self):
        return f"Task {self.index} of {self.total}"

    def valid(self, session, frame):
        return session.same_input(self.scope, session.input_scope()) and (
            not self.mark or frame is not None and self.mark.observed(frame, timed=True)
        )


LIMIT = 20
_TITLE = re.compile(
    r"(?:tasks?|task list|to-?dos?|checklist|do these|任务清单|任务列表|任務清單|任務列表|タスク一覧|タスクリスト)\s*[:：]",
    re.I,
)
_DIGITS = r"[0-9０-９一二三四五六七八九十]{1,2}"
_LINE = re.compile(r"[^\r\n\v\f\x1c-\x1e\x85\u2028\u2029]+")
_BOX = re.compile(r"(?:\[[xX ✓✔]\]|[☑☐✅✓✔])\ufe0f?")
_ITEM = re.compile(rf"(\s*)(?:([-+*•])\s+|（({_DIGITS})）\s*|({_DIGITS})[.．、）)]\s*)?({_BOX.pattern})?(.*)")
_HAN = "一 二 三 四 五 六 七 八 九 十 十一 十二 十三 十四 十五 十六 十七 十八 十九 二十".split()
_LINK = re.compile(
    r"\b(if|unless|otherwise|before|after|when|once|until|then|the following|the next .{0,10}lines?|previous (?:line|item)|as follows)\b"
    r"|^(?:假如|如果|若|仅当|僅當|只[有能]|除非|否[则則]|然[后後]|再(?![生起])|もし|ただし)"
    r"|[后後](?:\s*[,，、;；]|\s*$|再|才|请|請|方可|发[送给]|發[送給]|に)"
    r"|[时時](?:才|のみ|だけ|[,，、])|的[话話]|方可|前(?:不[要得能]|请勿|請勿)|場合|たら|なら|れば|てから|までは"
    r"|等我|(?:之|批准|[审審]批|[确確][认認]|通[过過])[后後才再]|[后後](?:付|提[交送]|[购購])"
    r"|下列|如下|下記|上記|原[样樣]|上一[行条條项項]|前の行"
    r"|(?:下面|[后後]面|以下|次の|下の)(?:的|の)?\s*(?:[\d一二三四五六七八九十两兩]{1,2}\s*)?"
    r"(?:[行句条條项項段文]|内容|內容|テキスト|リスト|$)"
    r"|(?:下面|[后後]面|以下)的?\s*[\d一二三四五六七八九十两兩]{1,2}\s*[点點](?![钟鐘半整\d])",
    re.I,
)


def _linked(text: str) -> bool:
    if "'" in text or "’" in text:
        text = re.sub(r"(?<=\w)['’](?=\w)", "", text)
    return bool(
        _LINK.search(text)
        or text.endswith((":", "：", ",", "，", "、"))
        or text.count('"') % 2
        or text.count("'") % 2
        or text.count("`") % 2
        or any(text.count(a) != text.count(b) for a, b in ("“”", "‘’", "「」", "『』", "《》", "〈〉", "()", "（）"))
    )


def pending(text: str) -> list[str] | None:
    """None keeps the original task. An empty list means every item is already done."""
    if not any(c in text for c in "\n\r[☐☑✅✓✔"):
        return None
    lines = (m[0].rstrip() for m in _LINE.finditer(text) if not m[0].isspace())
    first = next(lines, "")
    titled = _TITLE.fullmatch(first.strip())
    if titled:
        first = next(lines, "")
    items = []
    for i, line in enumerate(chain((first,), lines), 1):
        indent, bullet, wrapped, bare, mark, rest = _ITEM.fullmatch(line).groups()
        index = wrapped or bare
        style = indent, bool(bullet), bool(index), bool(mark)
        if i == 1:
            if not (titled or bullet or index or mark):
                return None  # a heading like "Write this note:" makes the list content
            layout = style
            boxes = bool(mark)
        if style != layout or not (mark or titled and (bullet or index)):
            break
        body = rest.lstrip()
        if len(body) > MAX_TYPE_CHARS:
            raise ValueError(f"Use at most {MAX_TYPE_CHARS} characters per task.")
        if not body or (mark and not rest[0].isspace()) or body.startswith("[") or _BOX.search(body) or _linked(body):
            break
        if index:
            number = int(index) if index.isdecimal() else _HAN.index(index) + 1 if index in _HAN else 0
            if number != i or not body[0].isalpha():
                break
        if mark is None or mark.rstrip("\ufe0f") in ("[ ]", "☐"):
            items.append(body)
            if len(items) > LIMIT:
                raise ValueError(f"Use at most {LIMIT} open tasks in one list.")
    else:
        return items if boxes or len(items) > 1 else None
    if boxes or _BOX.search(text):
        raise ValueError("List unfinished tasks separately.")
    return None
