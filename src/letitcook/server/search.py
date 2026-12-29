"""Check a submitted search on the bound Mac view, without reading another app or retrying."""

import asyncio
from contextlib import suppress

from ..commands import element_name
from ..instant import InstantError, Unverified, named_controls

_NOTICES = {
    "搜索": ("已确认搜索结果。", "没有搜索结果。", "搜索失败。", "已提交，结果未确认。"),
    "搜尋": ("已確認搜尋結果。", "沒有搜尋結果。", "搜尋失敗。", "已提交，結果未確認。"),
    "Search": ("Search results confirmed.", "No results.", "Search failed.", "Search submitted. Result unconfirmed."),
}


def _messages(term):
    # Compare whole headings. Treat the term literally, including punctuation.
    empty = ("No results", "No results found", "未找到结果", "没有搜索结果", "找不到結果", "沒有搜尋結果")
    failed = ("Search failed", "Search error", "搜索失败", "搜尋失敗")
    messages = dict.fromkeys(empty, "empty") | dict.fromkeys(failed, "failed")
    messages.update({k + ("." if k.isascii() else "。"): v for k, v in messages.items()})
    for query in (term, f'"{term}"', f"“{term}”", f"「{term}」"):
        for heading in ("Results for ", "Search results for "):
            messages[heading + query] = "found"
        messages["No results for " + query] = "empty"
        for heading in ("搜索结果", "搜尋結果"):
            messages[query + "的" + heading] = messages[heading + "：" + query] = "found"
    return messages


def _evidence(table, messages):
    states = set()
    for el in table.elements.values():
        if el["role"] not in ("AXStaticText", "AXHeading") or el.get("inexact"):
            continue
        if el["x"] < 0 or el["y"] < 0 or el["x"] + el["w"] > table.width or el["y"] + el["h"] > table.height:
            continue
        for key in ("value", "title", "label"):
            text = el.get(key, "")
            if state := messages.get(text):
                states.add(state)
    return states


async def verify_search(brain, original):
    sink = brain.executor
    session, before = sink.s, sink.bound_table
    field = before.get(sink.search["current_field"])
    button = before.get(brain._last_mutating_cmd.args["el"])
    label = element_name(field)
    found, empty, failed, unverified = _NOTICES.get(label, _NOTICES["Search"])
    messages = _messages(field["value"])
    prior = _evidence(original, messages) | _evidence(before, messages)
    seq = brain.last_input.seq
    # A fresh AX table may precede the press acknowledgement or follow a loading screen.
    # A repaint, a clock tick or an old result in the same location proves nothing.
    with suppress(TimeoutError):
        async with asyncio.timeout(brain.cfg.app_response_timeout_s):
            while not brain._stopping():
                frame = await brain.ring.wait_for(
                    lambda f, last=seq: f.seq > last or not brain.ring.current(f), newest=True, metadata=True
                )
                seq = frame.seq
                if not session.frame_ready(frame):
                    break
                table = await session.elements.wait_for(frame)
                if not table or frame.seq != brain.ring.seq or table is not session.current_table():
                    continue
                if session.instant_target() != sink.instant_target or brain._stopping():
                    break
                states = _evidence(table, messages)
                if states <= prior:
                    continue
                if not table.observed_after(brain.last_input, frame, brain.ring, search=session.private_capture):
                    prior.update(states)
                    continue
                if table.after_search != brain.timings[-1].extra["cmd_id"] or len(states) != 1 or states & prior:
                    continue
                pair = named_controls(table, label, ("field", "button"), field["value"])
                if not pair or (table.get(pair[0]), table.get(pair[1])) != (field, button):
                    continue
                if "failed" in states:
                    raise InstantError(failed)
                return empty if "empty" in states else found
    raise Unverified(unverified)
