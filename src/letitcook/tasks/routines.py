"""Portable steps from an acknowledged task. Never serialize a raw command or AX value."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..commands import MUTATING, Command, command_element, element_dialog, element_name, parse_line, quote
from ..decide.local import readings
from ..elements import ACTIONABLE, ElementTable
from ..redact import redact, retainable
from ..safety.gate import SENSITIVE_FIELD, SafetyGate, fast_name_ok

MAX_STEPS = 40
SEARCH_TITLE = "Search (term hidden)"
_QUERY = re.compile(r"((?ai:search for )|搜索 ?|搜尋 ?)([a-zA-Z]{2,40}|[一-鿿]{2,40})[.。!！]?")


def _public_line(value: Any, limit: int) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and bool(value.strip())
        and value.isprintable()
        and redact(value) == value
    )


def _search_field(el: dict) -> bool:
    # Unknown focus, a dialog, or a credential-like alias rules out recording
    # the whole task, including its request. Check again against the live field.
    name = element_name(el).casefold()
    return SafetyGate.fast_field(el) and (el["role"] == "AXSearchField" or "search" in name or name in {"搜索", "搜尋"})


def _word(request: str, index: int | None) -> str:
    # The Mac shows the same term in its review. A recognized query may
    # reference only that term, even when it repeats a word in the prefix.
    words = request.split()
    if query := _QUERY.fullmatch(request):
        words = [*query[1].split(), query[2]]
        if index != len(words):
            raise ValueError("invalid search term position")
    if type(index) is not int or not 1 <= index <= len(words):
        raise ValueError("invalid routine word")
    word = words[index - 1]
    if len(word) > 40 or not word.isalpha() or not fast_name_ok(word):
        raise ValueError("not a plain search term")
    return word


def _valid_goal(request: str, target: str) -> bool:
    return (
        _public_line(request, 512)
        and _public_line(target, 256)
        and retainable(request)
        and not any(SENSITIVE_FIELD.search(r) for r in readings(request))
    )


@dataclass(frozen=True)
class Step:
    action: str
    role: str = ""
    label: str = ""
    word: int | None = None

    def payload(self) -> dict:
        if self.action == "plan" and not self.role:
            return {"action": "plan"}
        result: dict[str, Any] = dict(action=self.action, role=self.role, label=self.label)
        if self.word is not None:
            result["word"] = self.word
        elif self.action == "type":
            result["parameter"] = "query"
        return result

    @classmethod
    def read(cls, data: dict, request: str) -> Step:
        if data == {"action": "plan"}:
            return cls("plan")
        if not isinstance(data, dict):
            raise ValueError("invalid routine step")
        action, role, label = data.get("action"), data.get("role"), data.get("label")
        if action not in ("press", "focus", "type", "plan") or not isinstance(role, str) or role not in ACTIONABLE:
            raise ValueError("invalid routine action or role")
        if not _public_line(label, 200):
            raise ValueError("invalid routine label")
        step = cls(action, role, label, data.get("word"))
        if action == "type":
            if not _search_field({"role": role, "title": label}):
                raise ValueError("not a search field")
            _word(request, step.word)
        elif "word" in data:
            raise ValueError("unexpected routine word")
        if data != step.payload():
            raise ValueError("unexpected routine field")
        if action == "press" and role == "AXCheckBox":  # older recordings lack the intended state
            return cls("plan", role, label)
        return step

    def resolve(self, table: ElementTable, request: str) -> Command | None:
        """Rebuild an element command for exactly one enabled target in this frame."""
        if self.action == "plan" or request == SEARCH_TITLE or table.truncated:
            return None
        matches = [
            (n, el)
            for n, el in table.elements.items()
            if (el["role"] == self.role or self.action == "type" and el["role"] in {"AXTextField", "AXSearchField"})
            and element_name(el) == self.label
        ]
        if len(matches) != 1:
            return None
        n, el = matches[0]
        if el["role"] != self.role or el.get("enabled") is False or element_dialog(el) or el.get("inexact"):
            return None
        line = f"{self.action} #{n}"
        if self.action == "type":
            if not _search_field(el):
                return None
            line += " " + quote(_word(request, self.word))
        cmd = parse_line(line, width=table.width, height=table.height, elements=table)
        return cmd if isinstance(cmd, Command) else None


@dataclass(frozen=True)
class Routine:
    request: str
    target: str
    steps: tuple[Step, ...]

    @classmethod
    def template(cls, target, role, label):
        if role not in ("AXSearchField", "AXTextField") or label not in ("Search", "搜索", "搜尋"):
            return None
        return cls(SEARCH_TITLE, target, (Step("type", role, label), Step("press", "AXButton", label)))

    @classmethod
    def from_controls(cls, target, table, controls):
        field, button = (table.get(n) for n in controls)
        if element_name(field) == element_name(button):
            return cls.template(target, field["role"], element_name(field))

    @property
    def search(self) -> bool:
        if len(self.steps) != 2:
            return False
        field, button = self.steps
        return (
            field.action == "type"
            and button.action == "press"
            and button.role == "AXButton"
            and field.label == button.label
            and field.label.casefold() in ("search", "搜索", "搜尋")
        )

    def payload(self) -> dict:
        return dict(request=self.request, target=self.target, steps=[step.payload() for step in self.steps])

    @classmethod
    def read(cls, data: dict) -> Routine:
        if not isinstance(data, dict) or set(data) != {"request", "target", "steps"}:
            raise ValueError("invalid routine")
        request, target, steps = data["request"], data["target"], data["steps"]
        if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
            raise ValueError("invalid routine")
        if request == SEARCH_TITLE:
            first = steps[0]
            if isinstance(first, dict) and _public_line(target, 256):
                plan = cls.template(target, first.get("role"), first.get("label"))
                if plan and data == plan.payload():
                    return plan
            raise ValueError("invalid search template")
        if not _valid_goal(request, target):
            raise ValueError("invalid routine")
        return cls(request, target, tuple(Step.read(step, request) for step in steps))


@dataclass
class Recording:
    request: str
    target: str
    steps: list[Step] = field(default_factory=list)
    eligible: bool = True
    word_steps: bool = True  # older clients only. A planner's "done" cannot verify a search.

    def acknowledge(self, cmd: Command, hit: dict | None = None) -> None:
        if not self.eligible or cmd.verb not in MUTATING:
            return
        if len(self.steps) >= MAX_STEPS or cmd.verb == "type" or "dictation_id" in cmd.args:
            self.eligible = False  # do not save a partial task or typing into unknown focus
            return
        el = command_element(cmd)
        action = cmd.verb.removeprefix("el_") if el else "plan"
        if hit is not None:
            el = hit
        if cmd.verb == "click" and cmd.args["button"] == "left" and cmd.args["count"] == 1:
            el, action = hit, "press"
        word = None
        if cmd.verb == "el_type":
            # Refer to a word the user supplied. Never copy the model's typed text.
            try:
                if not self.word_steps or not el or not _search_field(el):
                    self.eligible = False
                    return
                query = _QUERY.fullmatch(self.request)
                word = len(query[1].split()) + 1 if query else self.request.split().index(cmd.args["text"]) + 1
                if _word(self.request, word) != cmd.args["text"]:
                    raise ValueError("the field value was not the requested term")
            except ValueError:
                self.eligible = False
                return
        if not el or el["role"] not in ACTIONABLE or not element_name(el) or element_dialog(el) or el.get("inexact"):
            self.steps.append(Step("plan"))  # never reuse bare coordinates or key sequences
        else:
            if action == "press" and el["role"] == "AXCheckBox":
                action = "plan"  # a recorded press could undo the requested setting
            self.steps.append(Step(action, el["role"], element_name(el), word))

    def candidate(self, status: str) -> Routine | None:
        if status != "done" or not self.eligible or not self.steps or not _valid_goal(self.request, self.target):
            return None
        if not all(_public_line(s.label, 200) for s in self.steps if s.role):
            return None
        return Routine(self.request, self.target, tuple(self.steps))
