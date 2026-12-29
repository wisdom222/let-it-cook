"""Instant commands: matched before any model call, run through the safety
gate and the session's mode. No TCP, no model, no key, no real input."""

import asyncio
import json
import socket
import statistics
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from PIL import Image

from letitcook import instant
from letitcook.act.keys import ALIASES, KEY_CODES
from letitcook.capture.gate import encode_jpeg
from letitcook.commands import Command, Rejected, parse_line
from letitcook.config import Config
from letitcook.mac_apps import SETTINGS_PANES, open_kind
from letitcook.safety.gate import SafetyGate
from letitcook.server import Hub
from letitcook.server.dispatch import MissingKey
from letitcook.server.session import HEADER
from ws_test_server import APP_OWNER_TOKEN, owner_fields, socket_dir, ws_connection


# ------------------------------------------------------------------ grammar
@pytest.mark.parametrize(
    "text, kind, extra",
    [
        ("scroll down", "scroll", dict(dy=360)),
        ("Scroll up 5", "scroll", dict(dy=-600)),
        ("scroll down by 2 notches", "scroll", dict(dy=240)),
        ("scroll down a bit", "scroll", dict(dy=120)),
        ("scroll up a lot", "scroll", dict(dy=-960)),
        ("please scroll down.", "scroll", dict(dy=360)),
        ("Scroll down a full page", "scroll", dict(pages=1.0, dy=0)),
        ("scroll down a page", "scroll", dict(pages=1.0)),
        ("scroll up one whole screen", "scroll", dict(pages=-1.0)),
        ("scroll down 2 pages", "scroll", dict(pages=2.0)),
        ("scroll down three pages", "scroll", dict(pages=3.0)),
        ("scroll up half a page", "scroll", dict(pages=-0.5)),
        ("page down", "scroll", dict(pages=1.0)),
        ("Page up.", "scroll", dict(pages=-1.0)),
        ("Another page, please", "scroll", dict(pages=1.0)),
        ("one more page", "scroll", dict(pages=1.0)),
        ("next tab", "press", dict(keys=("control", "tab"))),
        ("go to the previous tab", "press", dict(keys=("control", "shift", "tab"))),
        ("zoom in", "press", dict(keys=("cmd", "="))),
        ("zoom out", "press", dict(keys=("cmd", "-"))),
        ("press cmd+t", "press", dict(keys=("cmd", "t"))),
        ("press cmd++", "press", dict(keys=("cmd", "+"))),
        ("press command + +", "press", dict(keys=("cmd", "+"))),
        ("press plus", "press", dict(keys=("+",))),
        ("press the + key", "press", dict(keys=("+",))),
        ("press command plus t", "press", dict(keys=("cmd", "t"))),
        ("press Command plus Shift plus T.", "press", dict(keys=("cmd", "shift", "t"))),
        ("press control plus plus", "press", dict(keys=("control", "+"))),
        ("press cmd+.", "press", dict(keys=("cmd", "."))),
        ("press .", "press", dict(keys=(".",))),
        # Any whitespace after the verb, not just a literal space (#422):
        # pasted text with a tab or nonbreaking space is still this command.
        ("press\tcmd+t", "press", dict(keys=("cmd", "t"))),
        ("press\u00a0cmd+t", "press", dict(keys=("cmd", "t"))),
        ("press command shift t", "press", dict(keys=("cmd", "shift", "t"))),
        ("press return", "press", dict(keys=("return",))),
        ("click", "click", dict(count=1, button="left")),
        ("double click", "click", dict(count=2)),
        ("double\tclick", "click", dict(count=2)),
        ("right-click here", "click", dict(button="right")),
        ("right\u00a0click", "click", dict(button="right")),
        # A run of whitespace between the modifier and "click" is still that
        # click (#422): pasted text often carries tabs, double spaces or
        # nonbreaking spaces, and none of them may downgrade the action.
        ("double  click", "click", dict(count=2)),
        ("right  click", "click", dict(button="right")),
        ("double\u00a0\u00a0click", "click", dict(count=2)),
        ("right \t click", "click", dict(button="right")),
        ("double \u00a0 click", "click", dict(count=2)),
        ("right\u2003click", "click", dict(button="right")),
        ("type hello world", "type", dict(text="hello world")),
        ("type ‘I’m  here’", "type", dict(text="I’m  here")),
        ('type "Let’s meet (Friday)"', "type", dict(text="Let’s meet (Friday)")),
        ('type "see you at 5, ok"', "type", dict(text="see you at 5, ok")),
        ("type\thello", "type", dict(text="hello")),
        ("type\u00a0hello", "type", dict(text="hello")),
        ("open Safari", "open", dict(text="Safari")),
        ("Open Text Edit", "open", dict(text="TextEdit")),
        ("open Chrome", "open", dict(text="Google Chrome")),
        ("Can you open up Google Chrome?", "open", dict(text="Google Chrome")),
        ("Please open up the Notes app", "open", dict(text="Notes")),
        ("Open Up Next", "open", dict(text="Up Next")),
        ("open\tSafari", "open", dict(text="Safari")),
        ("open\u00a0Safari", "open", dict(text="Safari")),
        ("open the Downloads folder", "open", dict(text="Downloads")),
        ("open System Settings", "open", dict(text="System Settings")),
        ("open ~/Projects", "open", dict(text="~/Projects")),
    ],
)
def test_grammar_matches(text, kind, extra):
    m = instant.match(text)
    assert m is not None and m.kind == kind
    for k, v in extra.items():
        assert getattr(m, k) == v


def test_settings_need_one_named_page_and_mac_support():
    assert len(set(SETTINGS_PANES.values())) == 12
    for alias, target in SETTINGS_PANES.items():
        phrase = f"Please open the {alias} settings." if alias[0].isascii() else f"请帮我打开{alias}设置。"
        assert instant.match(phrase) is None
        intent = instant.match(phrase, settings=True)
        assert intent == instant.Intent("settings", text=target)
        assert instant.plan(intent, 640, 400) == [f'open "{target}"']
    for text in ("請打開 藍牙 設定。", "Open Bluetooth settings, please!", "打开 Bluetooth 设置"):
        assert instant.match(text, settings=True).text == "Bluetooth Settings"
    for text in (
        "不要打开隐私权与安全性设定",
        "Don't open Wi-Fi settings",
        "Open Privacy & Security settings, actually don't",
    ):
        assert instant.needs_restatement(text)
    for text in (
        "打开蓝牙",
        "关闭蓝牙",
        "打开蓝牙设置并连接设备",
        "不要打开蓝牙设置",
        "Open Wi-Fi",
        "Open Safari Settings",
        "open passwords settings",
        "open bluetooth settings and connect",
        "open sound settings?",
        "open the sound settings\nopen Mail",
        "open wi-fi settings?ssid=abc",
    ):
        assert instant.match(text, settings=True) is None
    assert instant.match("Open System Settings", settings=True) == instant.Intent("open", text="System Settings")
    assert instant.match('Type "打开蓝牙设置"', settings=True) == instant.Intent("type", text="打开蓝牙设置")


@pytest.mark.parametrize(
    "text",
    [
        "rıght click",
        "clıck here",
        "zoom ın",
        "scroll down fıve pages",
        "swıtch to Notes",
        "preſſ seven",
        "open the fınd bar",
    ],
)
def test_nonstandard_letters_never_change_the_intended_action(text):
    assert instant.match(text, app="Safari", activate=True) is None
    assert instant.match(f'Type "{text}"') == instant.Intent("type", text=text)


@pytest.mark.parametrize(
    "text, app",
    [
        ("switch to safari", "Safari"),
        ("Please switch to the Calendar app.", "Calendar"),
        ("Switch to Chrome!", "Google Chrome"),
        ("Switch to Text Edit.", "TextEdit"),
        ("Switch to X Code", "Xcode"),
        ("请切换到 Fire Fox", "Firefox"),
        ("切换到访达", "Finder"),
        ("请切换到计算器。", "Calculator"),
        ("請切換到備忘錄", "Notes"),
        ("切换到 Xcode", "Xcode"),
        ("切换到文字编辑", "TextEdit"),
        ("请切换到系统设定。", "System Settings"),
        ("切换到讯息", "Messages"),
        ("切换到行事历", "Calendar"),
        ("切换到预览程式", "Preview"),
        ("請切換到預覽程式", "Preview"),
        ("切換到相片", "Photos"),
        ("Switch to the Notes application please", "Notes"),
    ],
)
def test_switch_needs_an_explicit_app_and_activation_support(text, app):
    assert instant.match(text) is None
    assert instant.match(text, activate=True) == instant.Intent("switch", text=app)


def test_all_mac_speech_fixtures_route_correctly_before_transcription():
    fixture = Path(__file__).parent / "fixtures/voice-bench/switches.json"
    for case in json.loads(fixture.read_text()).values():
        for text, app in case["requests"].items():
            assert instant.match(text, activate=True) == instant.Intent("switch", text=app)
        for text in case.get("distractors", []):
            assert instant.match(text, activate=True) is None


@pytest.mark.parametrize(
    "text",
    [
        "switch to dark mode",
        "switch to email",
        "switch to node",
        "switch to Safari eb",
        "switch to Google Chrome up",
        "switch to the mail lab",
        "switch to the Preview application then open a picture",
        "switch to code",
        "switch to sa fari",
        "switch to fire",
        "switch to ~/Documents",
        "switch to Safari and Mail",
        "switch to Safari.com",
        "switch to Notes instead of Mail",
        "switch to the last window",
        "切换到邮件然后发送",
        "切换到浏览器",
        "切换到下一页",
        "切换到 Safari，打开网站",
        "不要切换到访达",
        "切换到计算机",
        "切换到沙发",
        "别切换到文字编辑",
        "切换到系统设定然后退出",
        "切换到讯息或邮件",
        "切换到相片资料夹",
        "切换到行事历视图",
    ],
)
def test_switch_never_opens_a_guess_or_part_of_a_task(text):
    assert instant.match(text, activate=True) is None


def test_switching_tabs_still_navigates_in_place():
    assert instant.match("switch to the next tab", activate=True) == instant.match("next tab")


@pytest.mark.parametrize(
    "text, apps",
    [
        ("Open Safari and Mail", ("Safari", "Mail")),
        ("Open Chrome, Text Edit and Calendar, please.", ("Google Chrome", "TextEdit", "Calendar")),
        ("Please open Notes, Reminders, and X Code!", ("Notes", "Reminders", "Xcode")),
        ("请打开备忘录和日历。", ("Notes", "Calendar")),
        ("打開訪達、備忘錄與 Safari", ("Finder", "Notes", "Safari")),
        ("開啟系統設定、行事曆、郵件", ("System Settings", "Calendar", "Mail")),
        ("打开计算器以及文本编辑", ("Calculator", "TextEdit")),
    ],
)
def test_exact_mac_app_lists_keep_the_spoken_order(text, apps):
    assert instant.plan(instant.match(text), 1, 1) == [f'open "{name}"' for name in apps]


@pytest.mark.parametrize(
    "text,target,app",
    [
        ("Open Music", "Music", True),
        ("open my Music folder", "Music folder", False),
        ("Open the Home application", "Home.app", True),
        ("Open Home", "Home", False),
        ("Open Downloads app", "Downloads.app", True),
        ("Open the downloads folder", "downloads", False),
        ("请打开音乐。", "Music", True),
        ("请开启备忘录", "Notes", True),
        ("打开音乐应用", "Music", True),
        ("請開啟音樂應用程式", "Music", True),
        ("Open Apple Music", "Music", True),
        ("打开音乐资料夹", "Music folder", False),
        ("打開音樂資料夾", "Music folder", False),
        ("打开音乐文件夹", "Music folder", False),
        ("打开下载文件夹", "Downloads", False),
        ("打開下載資料夾", "Downloads", False),
        ("请切换到音乐", "Music", True),
        ("Open my Projects folder", "Projects folder", False),
        ("Open Notes folder", "Notes folder", False),
        ("Open my Music folder.", "Music folder", False),
    ],
)
def test_preserve_app_or_folder_in_the_mac_command(text, target, app):
    intent = instant.match(text, activate=True)
    assert intent and intent.opens_app is app
    assert open_kind(intent.text) == ("app" if app else "folder")
    assert instant.plan(intent, 1, 1) == [f'open "{target}"']


@pytest.mark.parametrize(
    "text",
    [
        "打开音乐资料加",
        "打开音乐文件夹然后删除文件",
        "不要打开音乐",
        "打开音乐应用设置",
        "Opened the Music folder",
        "Open the music tab",
    ],
)
def test_unclear_or_compound_phrases_do_not_launch_music(text):
    assert instant.match(text, activate=True) is None


@pytest.mark.parametrize(
    "text",
    [
        "Open Safari and mail the report",
        "Open Calendar and add 2 and 2",
        "open Safari and Downloads",
        "open Mail and Chrome and Google Chrome",
        "open Notes and Notes",
        "open Notes or Mail and Safari",
        "open Safari and mail.com",
        "open Safari and ~/Mail",
        "open Mail, Notes",
        "open Mail, and Safari",
        "open Safari and not Mail",
        "open Safari and Finder folder",
        "open Safari and Mail instead of Notes",
        "open Safari Mail",
        "Open Google Chrome Mail",
        "open text edit   system settings",
        "please open chrome and5fox",
        "open Notes andMail",
        "Open Safari & Calendar",
        "Open Text Edit end Calendar",
        "Open Notes plus System Settings",
        "Open Calendar Mail",
        "Open ChromeCalendar",
        "打开访达然后打开日历",
        "打开备忘录、备忘录",
        "打开备忘录还是日历",
        "打开日历和邮件并发给他",
        "打开照片和相片",
        "打开计算机和信息",
        "打开日历和",
        "打开日历和邮件，算了",
        "打开邮件，不是日历",
    ],
)
def test_a_list_needs_distinct_known_apps_and_an_unambiguous_join(text):
    assert instant.match(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "Don't open Safari and Mail",
        "打开备忘录和日历，不对",
        "不要打开备忘录和日历",
        "Open Notes and Mail, no wait",
        "Do not open Mail and nodes",
        "Open Finder in Safari no wait",
        "不要打开备忘录汉日历",
        "不要打开备忘录看日历",
    ],
)
def test_negated_or_revised_spoken_app_list_pauses(text):
    assert instant.needs_restatement(text)


@pytest.mark.parametrize(
    "name",
    [
        "Safari Technology Preview",
        "Google Chrome Dev",
        "Mail Assistant",
        "Notes.app",
        "Android Studio",
        "Research & Development",
    ],
)
def test_an_unknown_app_name_is_not_split_on_spaces(name):
    assert instant.match("Open " + name) == instant.Intent("open", text=name)


def test_every_key_survives_command_framing():
    for name, key in ({k: k for k in KEY_CODES} | ALIASES).items():
        intent = instant.match("press " + name)
        assert intent == instant.Intent("press", keys=(key,)), name
        (line,) = instant.plan(intent, 1, 1)
        assert parse_line(line).args["keys"] == [key], line


@pytest.mark.parametrize("digit", range(10))
def test_spoken_single_digits_are_mac_keys_only_in_complete_requests(digit):
    word = "zero one two three four five six seven eight nine".split()[digit]
    han = "零一二三四五六七八九"[digit]
    for phrase in (
        f"press {word}",
        f"Press the {word} key.",
        f"Please press number {word}!",
        f"press{digit}",
        f"press the{digit} key",
        f"Press number{digit}",
        f"按下数字{han}",
        f"请按{han}键",
        f"請按下數字 {digit} 鍵。",
    ):
        intent = instant.match(phrase)
        assert intent == instant.Intent("press", keys=(str(digit),)), phrase
        assert instant.plan(intent, 10, 10) == [f"press {digit}"]


@pytest.mark.parametrize(
    "phrase",
    [
        "press 70",
        "press07",
        "press two three",
        "press seven or eight",
        "press seven twice",
        "press seventy",
        "press the seven button",
        "don't press seven",
        "press seven then enter",
        "press seven no wait",
        "pressone",
        "press theone",
        "按下数字七十",
        "按数字七零",
        "按一下七",
        "按下七",
        "按期键",
        "按下数字七的按钮",
        "不要按下数字七",
        "按七键然后回车",
        "按下数字七不对",
        "请按七个键",
        "請按一下",
        "第七鍵",
    ],
)
def test_never_guess_a_digit_or_start_a_compound_request(phrase):
    assert instant.match(phrase) is None


@pytest.mark.parametrize("keys", ["cmd+", "+t", "++", "cmd+++t", "cmd++q", "cmd+cmd+q", "x y", "command q a", "a cmd"])
def test_no_partial_or_ambiguous_direct_chords(keys):
    assert instant.match("press " + keys) is None


def test_spoken_quit_still_requires_confirmation():
    (line,) = instant.plan(instant.match("press command plus q"), 1, 1)
    assert line == "press cmd+q"
    gate = SafetyGate(decider=None, confirmations=False)
    assert asyncio.run(gate.check(parse_line(line))).action == "confirm"


@pytest.mark.parametrize(
    "text",
    [
        "find the cheapest flight to Lisbon",
        "open settings and turn on dark mode",
        "open the file in Preview",
        "type a reply to Anna",
        "type hello actually goodbye",
        "type hello not goodbye",
        "open Calendar instead of Notes",
        "open Mail or Notes",
        'type "one" and "two"',
        "type 'one' then 'two'",
        "type “one“",
        "type 「one",
        "type thanks, see you then",
        "press the blue button",
        "scroll down and click buy",
        "scroll down 500",
        "click the Send button",
        "again",  # no scroll yet
        "a little more",
        "",
        "   ",
        "type",
        "open",
    ],
)
def test_everything_else_goes_to_the_model(text):
    assert instant.match(text) is None


@pytest.mark.parametrize("gap", [" \t\u00a0", " " * 600], ids=["mixed", "padded"])
def test_strip_only_the_separators_of_trailing_words(gap):
    assert instant.match(f"open my Rain  Notes{gap}APP,{gap}Please.!") == instant.Intent("open", text="Rain  Notes")
    assert instant.match(f"open the Downloads{gap}folder{gap}application") == instant.Intent("open", text="Downloads")
    assert instant.match(f"press the ctrl+t{gap}keys{gap}please") == instant.Intent("press", keys=("control", "t"))
    assert instant.match(f'type "hello  there"{gap}please') == instant.Intent("type", text="hello  there")
    assert instant.match(f"scroll down,,{gap}please!") is None


def test_padded_requests_match_or_fall_through_promptly():
    # Pasted columns can contain long runs of spaces. As in the safety
    # timing test, take the best of three to tolerate a busy runner.
    gap = " " * 1900
    elapsed = []
    for _ in range(3):
        start = time.perf_counter()
        assert instant.match(f'type "A{gap}B"') == instant.Intent("type", text=f"A{gap}B")
        assert instant.match(f"press ctrl{gap}t") == instant.Intent("press", keys=("control", "t"))
        assert instant.match(f"open Downloads{gap}folder") == instant.Intent("open", text="Downloads")
        assert instant.match(f"open Notes{gap}and type hello") is None
        assert instant.match(f"switch to{gap}Safari?", activate=True) is None
        assert instant.match(f"切换到{gap}-", activate=True) is None
        assert instant.match(f"Switch to Notes{gap}app", activate=True) == instant.Intent("switch", text="Notes")
        assert instant.match(f"scroll down,{gap}please continue") is None
        elapsed.append(time.perf_counter() - start)
    assert min(elapsed) < 0.05, elapsed


def test_again_and_a_little_more_only_within_15_s_of_a_scroll():
    last = (100.0, 0, 360)
    again = instant.match("again", last_scroll=last, now=114.9)
    assert again.kind == "repeat" and again.scale == 1.0
    more = instant.match("a little more", last_scroll=last, now=101)
    assert more.kind == "repeat" and more.scale == 0.5
    assert instant.plan(more, 200, 100) == ["scroll 100 50 0 180"]
    assert instant.plan(again, 200, 100) == ["scroll 100 50 0 360"]
    assert instant.match("again", last_scroll=last, now=115.1) is None
    assert instant.match("keep going", last_scroll=(0, 0, -120), now=3).dy == -120
    # Half of a one-line scroll is still one line, same direction.
    assert instant.plan(instant.match("a bit more", last_scroll=(0, 0, -40), now=1), 10, 10) == ["scroll 5 5 0 -40"]


def test_a_page_is_most_of_the_frame_height_and_another_page_repeats_it():
    """Demo parity: "Scroll down a full page" then "Another page, please" run
    with no model call, so they fit a 3 to 4 second budget."""
    page = instant.match("Scroll down a full page")
    assert instant.plan(page, 1280, 800) == ["scroll 640 400 0 680"]  # 85% of 800
    assert instant.plan(instant.match("scroll up 2 pages"), 1280, 800) == ["scroll 640 400 0 -1360"]
    assert instant.plan(instant.match("scroll down half a page"), 1280, 800, (10, 20)) == ["scroll 10 20 0 340"]
    # Within 15 s of a scroll, "another page" repeats that scroll, direction included.
    up = instant.match("Another page, please", last_scroll=(100.0, 0, -680), now=105.0)
    assert up.kind == "repeat" and instant.plan(up, 1280, 800) == ["scroll 640 400 0 -680"]
    # Later than that, or with no scroll before, it is one page down.
    late = instant.match("another page", last_scroll=(100.0, 0, -680), now=130.0)
    assert late.kind == "scroll" and late.pages == 1.0
    assert instant.match("another one", last_scroll=(100.0, 0, 680), now=101.0).kind == "repeat"
    # Not page scrolls: these still go to the model.
    for text in (
        "another",
        "another one",
        "scroll down 40 pages",
        "scroll down a page and click the link",
        "go to the next page of results",
        "another tab",
    ):
        assert instant.match(text) is None, text


def test_plan_lines_parse_and_pass_through_the_gate():
    lines = []
    for text in ["scroll down", "next tab", "zoom in", "press cmd+t", "type hi", "open Safari"]:
        lines += instant.plan(instant.match(text), 640, 400)
    assert lines == [
        "scroll 320 200 0 360",
        "press control+tab",
        "press cmd+=",
        "press cmd+t",
        'type "hi"',
        'open "Safari"',
    ]
    for line in lines:
        assert isinstance(parse_line(line, width=640, height=400), Command)
    # The click needs the pointer; outside the frame it is refused.
    click = instant.match("click")
    assert instant.plan(click, 640, 400, (10, 20)) == ["click 10 20"]
    assert instant.plan(instant.match("right click"), 640, 400, (10, 20)) == ["click 10 20 right"]
    assert instant.plan(instant.match("double click"), 640, 400, (10, 20)) == ["double 10 20"]
    with pytest.raises(instant.InstantError):
        instant.plan(click, 640, 400, None)
    with pytest.raises(instant.InstantError):
        instant.plan(click, 640, 400, (700, 20))
    # Scrolls land at the pointer when it is over the frame.
    assert instant.plan(instant.match("scroll up"), 640, 400, (5, 6)) == ["scroll 5 6 0 -360"]


@pytest.mark.parametrize(
    "platform",
    [
        "macos",
    ],
)
def test_open_is_a_gated_command(monkeypatch, platform):
    # The client's own platform, with its brain on the same machine.
    gate = SafetyGate()
    cmd = parse_line('open "Safari"')
    assert isinstance(cmd, Command) and cmd.verb == "open" and cmd.args["text"] == "Safari"
    assert isinstance(parse_line('open ""'), Rejected)
    assert gate.needs_risk_check(cmd)
    # Scrolls and the tab and zoom combos are navigation: no risk call.
    for text in ["scroll down", "next tab", "previous tab", "zoom in", "zoom out"]:
        line = instant.plan(instant.match(text), 640, 400)[0]
        assert not gate.needs_risk_check(parse_line(line, width=640, height=400)), line
    # Dangerous text typed instantly is still denied by the gate's rules.
    typed = instant.plan(instant.match('type "sudo rm -rf /"'), 10, 10)[0]
    assert asyncio.run(gate.check(parse_line(typed))).action == "deny"


def test_pointer_maps_through_region_or_display():
    class F:
        width, height = 128, 96
        meta = {"display": 7}

    displays = {7: {"id": 7, "width_pt": 64, "height_pt": 48, "scale": 2, "origin": [100, 50]}}
    assert instant.pointer_in_frame(110, 60, F, displays) == (20, 20)
    assert instant.pointer_in_frame(99, 60, F, displays) is None
    assert instant.pointer_in_frame(110, 60, F, {}) is None
    F.meta = {"display": 7, "region": [0, 0, 256, 192]}
    assert instant.pointer_in_frame(128, 96, F, displays) == (64, 48)
    assert instant.pointer_in_frame(float("nan"), 1, F, displays) is None


# ------------------------------------------------------------- session wire
def frame(seq=17, color="white", ts=0.5):
    image = color if isinstance(color, Image.Image) else Image.new("RGB", (128, 96), color)
    return HEADER.pack(1, ts, seq) + encode_jpeg(image)


async def send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


async def until(ws, kind, **fields):
    async with asyncio.timeout(3):
        while True:
            event = json.loads(await ws.recv())
            data = event["data"]
            if event["type"] == kind and fields.items() <= data.items():
                return data


class NoNetwork:
    """Block IP network requests and DNS. The test harness uses Unix sockets."""

    def __init__(self, monkeypatch):
        self.calls = []
        real_connect = socket.socket.connect
        real_connect_ex = socket.socket.connect_ex
        me = self

        def leaves_process(sock, address):
            return sock.family in (socket.AF_INET, socket.AF_INET6)

        def connect(sock, address):
            if leaves_process(sock, address):
                me.calls.append(("connect", address))
                raise AssertionError(f"network call to {address}")
            return real_connect(sock, address)

        def connect_ex(sock, address):
            if leaves_process(sock, address):
                me.calls.append(("connect_ex", address))
                raise AssertionError(f"network call to {address}")
            return real_connect_ex(sock, address)

        def getaddrinfo(*args, **kwargs):
            me.calls.append(("getaddrinfo", args[:2]))
            raise AssertionError("DNS lookup")

        def no_model(*args, **kwargs):
            me.calls.append(("model", args[:1]))
            raise AssertionError("a model was built")

        monkeypatch.setattr(socket.socket, "connect", connect)
        monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
        monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
        monkeypatch.setattr("letitcook.server.session.get_provider", no_model)


@asynccontextmanager
async def client(mode="dry-run", *, capabilities=(), **cfg):
    # A real provider and decider spec with no key set: instant commands must
    # not need either.
    config = Config(**{"provider": "openai:gpt-6-luna", "decider": "openai:gpt-6-luna", "stt": "fake:search", **cfg})
    hub = Hub(config, owner_token=APP_OWNER_TOKEN)  # the app that started the brain
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await send(
                ws,
                "session.create",
                mode=mode,
                modes=["dry-run", "background", "drive"],
                capabilities=list(capabilities),
                drive_consent=True,
                **owner_fields(),
                displays=[dict(id=7, width_pt=64, height_pt=48, scale=2, origin=[100, 50])],
            )
            await until(ws, "computer.label.updated", label="Listening")
            await ws.send(frame())
            await send(ws, "media.frame.meta", seq=17, display=7)
            s = next(iter(hub.sessions))
            await s.ring.wait_first()
            yield ws, s


async def ack(ws, c, ok=True, error=None, observed=None):
    r = dict(cmd_id=c["cmd_id"], at=1, ok=ok)
    if error:
        r["error"] = error
    if observed is not None:
        r["observed"] = observed
    await send(ws, "computer.command.results", results=[r])


async def scroll_frame(ws, seq=18, color="blue", **meta):
    await ws.send(frame(seq, color, ts=2))
    data = dict(display=7, changed_rect=[0, 0, 128, 96], captured=1.5)
    await send(ws, "media.frame.meta", seq=seq, **(data | meta))


def test_no_network_blocks_tcp(monkeypatch):
    net = NoNetwork(monkeypatch)
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        own = server.getsockname()
        # Even a local model should never receive an instant command.
        blocked = [own, ("127.0.0.1", 9), ("127.0.0.2", own[1])]
        for address in blocked:
            with socket.socket() as outside, pytest.raises(AssertionError, match="network call"):
                outside.connect(address)
    assert net.calls == [("connect", a) for a in blocked]


def test_done_check_scroll_down_text_to_posted_event_under_50_ms_no_network(monkeypatch):
    """Done check: typed "scroll down" -> `computer.commands` posted to the
    client and acknowledged, under 50 ms, with zero network calls."""
    for name in ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    net = NoNetwork(monkeypatch)
    to_command, to_ack = [], []

    async def run():
        async with client("dry-run") as (ws, s):
            for _ in range(7):
                t0 = time.perf_counter()
                await send(ws, "input.text.append", text="scroll down")
                c = (await until(ws, "computer.commands"))["cmds"][0]
                to_command.append((time.perf_counter() - t0) * 1000)
                assert c["line"] == "scroll 64 48 0 360" and c["mode"] == "dry-run"
                await ack(ws, c)
                report = await until(ws, "clock.report", cmd_id=c["cmd_id"])
                to_ack.append((time.perf_counter() - t0) * 1000)
                assert report["inf"] is not None
                await until(ws, "computer.label.updated", label="Listening")
                await asyncio.wait_for(s.job, 1)

    asyncio.run(run())
    print(
        f"\ninstant scroll: text->posted median {statistics.median(to_command):.1f} ms "
        f"(max {max(to_command):.1f}), text->acknowledged median {statistics.median(to_ack):.1f} ms "
        f"(max {max(to_ack):.1f}), network calls {len(net.calls)}"
    )
    assert net.calls == []
    assert statistics.median(to_command) < 50
    assert statistics.median(to_ack) < 50


@pytest.mark.parametrize("chord", ["control plus command plus q", "option plus command plus escape", "cmd shift q"])
def test_spoken_system_shortcuts_never_reach_the_mac(monkeypatch, chord):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("drive", stt="fake:press " + chord) as (ws, s):
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 24000)
            await send(ws, "input.audio.end")
            await until(ws, "error", code="instant")
            await asyncio.wait_for(s.job, 1)
            assert not s.acted and not s.pending and s.stopped

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("voice", [False, True])
@pytest.mark.parametrize("error", [None, "action_unverified", "open_timeout"])
def test_switch_waits_for_the_mac_and_never_retries(monkeypatch, voice, error):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("drive", capabilities=["open.active"], stt="fake:switch to safari") as (ws, s):
            if voice:
                # The fake recognizer returns three words per second.
                await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 14400)
                await send(ws, "input.audio.end")
            else:
                await send(ws, "input.text.append", text="切换到 Safari")
            assert (await until(ws, "computer.safety.finished"))["outcome"] == "allow"
            (command,) = (await until(ws, "computer.commands"))["cmds"]
            assert command["line"] == 'open "Safari"' and command["mode"] == "drive"
            assert not s.job.done()
            await ack(ws, command, ok=not error, error=error, observed=None if error else APP_OPEN)
            await asyncio.wait_for(s.job, 1)
            if error:
                warning = (await until(ws, "error", code="unverified"))["message"]
                assert "may have gone through" in warning and "Safari" not in warning
            result = await until(ws, "task.updated", state="stopped" if error else "done")
            assert result["outcome"] == ("unverified" if error else "completed")
            assert not s.pending and len(s.acted) <= 1

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize(
    "mode, case",
    [(m, c) for m in ("drive", "background") for c in ("verified", "app", "unknown", "wrong-via", "missing")]
    + [("dry-run", "verified")],
)
def test_settings_wait_for_one_local_receipt(monkeypatch, mode, case):
    net = NoNetwork(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")

    async def run():
        async with client(mode, capabilities=["open.settings"], stt="fake:open bluetooth settings") as (ws, s):
            if mode == "drive":
                await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 14400)
                await send(ws, "input.audio.end")
            else:
                await send(ws, "input.text.append", text="打開藍牙設定")
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            assert cmd["line"] == 'open "Bluetooth Settings"' and cmd["settings_pane"] is True and cmd["mode"] == mode
            receipt = dict(open="settings", via="workspace", destination="matched")
            if mode == "dry-run":
                receipt = dict(open="settings", via="dry-run")
            elif case == "app":
                receipt["open"] = "app"
            elif case == "missing":
                del receipt["destination"]
            elif case == "wrong-via":
                receipt["via"] = "pid-events"
            elif case == "unknown":
                receipt["destination"] = True
            await ack(ws, cmd, observed=receipt)
            await asyncio.wait_for(s.job, 1)
            ok = mode == "dry-run" or case == "verified"
            assert (s.serial, len(s.pending), bool(s.unverified)) == (1, 0, not ok)
            await until(ws, "task.updated", state="done" if ok else "stopped")

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize(
    "text, case",
    [("switch to Safari", c) for c in ("dry-run", "legacy", "compound")]
    + [("Open sound settings", "legacy")]
    + [
        (t, c)
        for c in ("external", "private", "target", "mcp", "replay", "planner")
        for t in ("switch to Safari", "Open Notes and Mail", "打开声音设置")
    ],
)
def test_no_direct_switch_or_app_list_outside_the_supported_session(monkeypatch, text, case):
    net = NoNetwork(monkeypatch)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    async def run():
        async with client("drive", capabilities=["open.active", "open.settings"]) as (_, s):
            if case == "external":
                s.owner = False
            if case == "legacy":
                s.capabilities.clear()
            if case == "private":
                s.capture_mode = "app"
            if case == "target":
                s.target_app = "Mail"
            with pytest.raises(MissingKey):
                await s.start(
                    "switch to Safari and Mail" if case == "compound" else text,
                    mode=case if case == "dry-run" else None,
                    user=case != "mcp",
                    key="history" if case == "replay" else None,
                    provider=s.cfg.provider if case == "planner" else None,
                )
            assert not s.acted and s.job is None

    asyncio.run(run())
    assert not net.calls


APP_OPEN = {"via": "workspace", "open": "app"}


@pytest.mark.parametrize(
    "spoken,target,kind",
    [
        ("打开音乐文件夹", "Music folder", "folder"),
        ("Open Home app", "Home.app", "app"),
        ("Open Sample Editor app", "Sample Editor", "app"),
        ("Open example.org", "https://example.org", "url"),
        ("Open mailto:info@example.org", "mailto:info@example.org", "draft"),
    ],
)
@pytest.mark.parametrize("via,correct", [("workspace", True), ("workspace", False), ("pid-events", True)])
def test_shortcuts_require_the_matching_workspace_receipt(monkeypatch, spoken, target, kind, via, correct):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            await s.start(spoken, user=True)
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            assert cmd["line"] == f'open "{target}"'
            seen = kind if correct else "folder" if kind == "app" else "app"
            receipt = {"open": seen, "via": via}
            if kind == "url":
                receipt["destination"] = "matched"
            await ack(ws, cmd, observed=receipt)
            await asyncio.wait_for(s.job, 1)
            success = seen == kind and via == "workspace"
            final = await until(ws, "task.updated", state="done" if success else "stopped")
            assert final["outcome"] == ("completed" if success else "unverified")
            assert s.serial == 1 and not s.pending

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("text", ["switch to Safari", "请切换到日历。"])
def test_background_explains_switching_without_opening_or_changing_the_keyboard_target(monkeypatch, text):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            await s.start(text, user=True)
            await asyncio.wait_for(s.job, 1)
            assert "Drive" in (await until(ws, "error", code="instant"))["message"]
            assert (await until(ws, "task.updated", state="stopped"))["outcome"] == "stopped"
            assert not s.serial and not s.pending and not s.acted and s.mode == "background"

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("mode", ["background", "drive", "dry-run"])
@pytest.mark.parametrize("spoken", [True, False])
def test_app_list_uses_one_checked_command_per_app(monkeypatch, mode, spoken):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client(mode, stt="fake:open safari and mail") as (ws, s):
            if spoken:
                await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 19200)
                await send(ws, "input.audio.end")
            else:
                await s.start("打开 Safari 和邮件", user=True)
            obs = APP_OPEN if mode != "dry-run" else {"via": "dry-run", "open": "app"}
            for seq, app in enumerate(["Safari", "Mail"], 1):
                assert (await until(ws, "computer.safety.finished"))["outcome"] == "allow"
                (c,) = (await until(ws, "computer.commands"))["cmds"]
                assert c["line"] == f'open "{app}"' and c["mode"] == mode
                assert s.serial == seq and list(s.pending) == [c["cmd_id"]]
                await send(ws, "client.state", frontmost_app=app if mode == "drive" else "Finder", held=[])
                await ack(ws, c, observed=obs)
            await asyncio.wait_for(s.job, 1)
            assert (await until(ws, "task.updated", state="done"))["outcome"] == "completed"
            assert not s.pending and s.serial == 2

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("step", [1, 2, 3])
@pytest.mark.parametrize("case", ["folder", "via", "missing", "timeout", "refused", "stopped"])
def test_app_list_stops_at_the_first_missing_or_wrong_receipt(monkeypatch, step, case):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            await s.start("Open Calendar, Reminders and Notes", user=True)
            previous = None
            for i in range(step):
                (c,) = (await until(ws, "computer.commands"))["cmds"]
                if previous:
                    await ack(ws, previous, observed=APP_OPEN)  # a late duplicate cannot authorize this step
                if i + 1 < step:
                    await ack(ws, c, observed=APP_OPEN)
                previous = c
            if case == "stopped":
                await s.stop()
                await ack(ws, c, observed=APP_OPEN)
            else:
                error = {"timeout": "open_timeout", "refused": "open_not_found"}.get(case)
                obs = {"folder": dict(APP_OPEN, open="folder"), "via": dict(APP_OPEN, via="pid-events")}.get(case)
                await ack(ws, c, ok=not error, error=error, observed=obs)
                await asyncio.wait_for(s.job, 1)
            result = await until(ws, "task.updated", state="stopped")
            assert result["outcome"] == ("stopped" if case in ("refused", "stopped") else "unverified")
            assert not s.pending and s.serial == step
            if step > 1 and case == "refused":
                assert f"{step - 1} of 3" in result["notes"][-1]

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("text", ["Switch to Notes", "Open Notes", "打開備忘錄"])
def test_one_known_app_also_needs_the_mac_launch_receipt(monkeypatch, text):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("drive", capabilities=["open.active"]) as (ws, s):
            await s.start(text, user=True)
            (c,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, c)
            await asyncio.wait_for(s.job, 1)
            assert (await until(ws, "task.updated", state="stopped"))["outcome"] == "unverified"
            assert not s.pending and s.serial == 1

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("reply", ["decline", "paused", "no_ack"])
def test_app_list_never_continues_after_a_failed_safety_or_delivery_check(monkeypatch, reply):
    from letitcook.safety.gate import Verdict

    net = NoNetwork(monkeypatch)

    async def review(self, cmd, *args, **kwargs):
        return Verdict("confirm" if cmd.args["text"] == "Mail" else "allow")

    monkeypatch.setattr(SafetyGate, "assess", review)

    async def run():
        async with client("background") as (ws, s):
            await s.start("Open Notes, Mail and Calendar", user=True)
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0], observed=APP_OPEN)
            review = await until(ws, "confirm.request")
            if reply == "paused":
                await send(ws, "client.state", frames_held="hidden")
            await send(ws, "confirm.reply", confirm_id=review["confirm_id"], approved=reply != "decline")
            if reply == "no_ack":
                (c,) = (await until(ws, "computer.commands"))["cmds"]
                s.resolve(c["cmd_id"], None)
            await asyncio.wait_for(s.job, 1)
            result = await until(ws, "task.updated", state="stopped")
            assert result["outcome"] == ("unverified" if reply == "no_ack" else "stopped")
            assert "1 of 3" in result["notes"][-1]
            assert s.serial == 2 and len(s.acted) == 1 and not s.pending

    asyncio.run(run())
    assert not net.calls


def test_instant_runs_through_gate_and_mode(monkeypatch):
    NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            await send(ws, "client.state", held=[], frontmost_app="Safari", keys_front=True, front_revision=1)
            await send(ws, "input.text.append", text="next tab")
            safety = await until(ws, "computer.safety.finished")
            assert safety["outcome"] == "allow"  # control+tab is a safe navigation combo
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "press control+tab" and c["mode"] == "background"
            await ack(ws, c, observed={"via": "pid-events", "tab": "next"})
            done = await until(ws, "task.updated", state="done")
            assert done["title"] == "next tab"
            await asyncio.wait_for(s.job, 1)

            # The gate's rules apply: dangerous text is denied, nothing is sent.
            await send(ws, "input.text.append", text='type "sudo rm -rf ~"')
            assert (await until(ws, "computer.safety.finished"))["outcome"] == "block"
            err = await until(ws, "error", code="instant")
            assert "did not run" in err["message"]
            await asyncio.wait_for(s.job, 1)
            assert not any(v == "type" for _, v, _ in s.acted)

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["background", "drive"])
@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "unchanged",
        "heartbeat",
        "old",
        "delayed",
        "no_time",
        "no_meta",
        "display",
        "crop",
        "banner",
        "side",
        "switch",
        "switch_back",
        "held",
        "windows",
        "invalid",
        "button",
    ],
)
def test_a_scroll_ack_alone_never_verifies_motion_or_enables_a_repeat(monkeypatch, mode, case):
    NoNetwork(monkeypatch)

    async def run():
        async with client(mode, app_response_timeout_s=0.08) as (ws, s):
            await send(ws, "client.state", frontmost_app="Notes")
            await send(ws, "input.text.append", text="scroll down")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, c)
            if case == "no_meta":
                await ws.send(frame(18, "blue", ts=2))
            elif case == "delayed":
                # The repaint predates input. Only two corners change afterwards.
                await scroll_frame(ws, captured=0.9)
                image = Image.new("RGB", (128, 96), "blue")
                image.paste("white", (0, 0, 8, 8))
                image.paste("white", (120, 88, 128, 96))
                await scroll_frame(ws, 19, image)
            elif case != "missing":
                if case in ("switch", "switch_back"):
                    await send(ws, "client.state", frontmost_app="Mail")
                    if case == "switch_back":
                        await send(ws, "client.state", frontmost_app="Notes")
                if case == "held":
                    await send(ws, "client.state", frontmost_app="Notes", frames_held="hidden")
                    await send(ws, "client.state", frontmost_app="Notes")
                meta = {
                    "unchanged": dict(color="white"),
                    "heartbeat": dict(changed_rect=[]),
                    "old": dict(captured=0.9),
                    "no_time": dict(captured=None),
                    "display": dict(display=8),
                    "crop": dict(region=[110, 50, 64, 48]),
                    "windows": dict(windows=3),
                    "invalid": dict(changed_rect=[0, 0, 0, 0]),
                    "side": dict(changed_rect=[106, 20, 22, 50]),
                    "button": dict(changed_rect=[60, 45, 18, 6]),
                    "banner": dict(changed_rect=[0, 0, 128, 10]),
                }.get(case, {})
                await scroll_frame(ws, **meta)
            await asyncio.wait_for(s.job, 1)
            task = s.describe(s.tasks.list()[-1])
            assert task["state"] == "stopped" and task["outcome"] == "unverified"
            assert s.last_scroll is None and len(s.acted) == 1
            assert "scroll" in task["notes"][-1].lower() and "did not run" not in task["notes"][-1]
            assert (await until(ws, "error", code="unverified"))["message"] == task["notes"][-1]
            assert not s.ring._waiters and not s.pending

    asyncio.run(run())


@pytest.mark.parametrize("pointer, later", [(110, False), (150, False), (150, True)])
def test_motion_in_the_other_column_cannot_authorize_again(monkeypatch, pointer, later):
    NoNetwork(monkeypatch)

    async def run():
        async with client("background", app_response_timeout_s=0.1) as (ws, s):
            image = Image.new("RGB", (128, 96), "white")
            for y in range(0, 96, 16):
                image.paste("black", (0, y, 128, y + 8))
            await scroll_frame(ws, 18, image, captured=0.8)
            await send(ws, "input.text.append", text="scroll down", pointer=dict(x=pointer, y=74))
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            for y in range(0, 96, 16):
                image.paste("white", (0, y, 48, y + 8))
                image.paste("black", (0, y + 8, 48, y + 16))
            await scroll_frame(ws, 19, image, changed_rect=[0, 0, 48, 96])
            if later:
                await scroll_frame(ws, 20, "green")
            await asyncio.wait_for(s.job, 1)
            moved = pointer == 110 or later
            assert bool(s.last_scroll) == moved
            assert s.describe(s.tasks.list()[-1])["state"] == ("done" if moved else "stopped")

    asyncio.run(run())


@pytest.mark.parametrize("before_ack", [True, False])
def test_a_valid_scroll_frame_can_beat_the_ack_and_an_unverified_repeat_clears_it(monkeypatch, before_ack):
    NoNetwork(monkeypatch)

    async def run():
        async with client("background", app_response_timeout_s=0.12) as (ws, s):
            await send(ws, "input.text.append", text="向下滚动")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            if not before_ack:
                await ack(ws, c)
            await scroll_frame(ws, captured=0.8)  # changed but already on its way before the scroll
            await scroll_frame(ws, 19, "green")
            if before_ack:
                await ack(ws, c)
            await asyncio.wait_for(s.job, 1)
            assert s.last_scroll and (await until(ws, "task.updated", state="done"))["outcome"] == "completed"
            await send(ws, "input.text.append", text="again")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await scroll_frame(ws, 20, "green")
            await asyncio.wait_for(s.job, 1)
            assert not s.last_scroll and len(s.acted) == 2
            assert "scroll" in (await until(ws, "error", code="unverified"))["message"].lower()

    asyncio.run(run())


def test_stop_during_scroll_verification_releases_the_frame_wait(monkeypatch):
    NoNetwork(monkeypatch)

    async def run():
        async with client("background", app_response_timeout_s=60) as (ws, s):
            await send(ws, "input.text.append", text="scroll up")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, c)
            async with asyncio.timeout(1):
                while not s.ring._waiters:
                    await asyncio.sleep(0)
                await s.stop()
            await scroll_frame(ws)
            assert s.job.cancelled() and s.last_scroll is None
            assert not s.ring._waiters and not s.pending
            assert (await until(ws, "task.updated", state="stopped"))["outcome"] == "stopped"

    asyncio.run(run())


def test_again_repeats_the_last_scroll_and_click_uses_the_pointer(monkeypatch):
    NoNetwork(monkeypatch)

    async def run():
        async with client("drive") as (ws, s):
            await send(ws, "client.state", frontmost_app="Notes", held=[])
            await send(ws, "input.text.append", text="scroll down 2", pointer=dict(x=110, y=60))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "scroll 20 20 0 240" and c["mode"] == "drive"
            await ack(ws, c)
            await scroll_frame(ws)
            await asyncio.wait_for(s.job, 1)
            # No pointer with this request (typed): the frame centre.
            await send(ws, "input.text.append", text="a little more")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "scroll 64 48 0 120"
            await ack(ws, c)
            await scroll_frame(ws, 19, "green")
            await asyncio.wait_for(s.job, 1)
            # A typed "click" has no pointer: nothing is clicked.
            await send(ws, "input.text.append", text="click")
            assert "pointer" in (await until(ws, "error", code="instant"))["message"]
            await asyncio.wait_for(s.job, 1)
            await send(ws, "input.text.append", text="click", pointer=dict(x=110, y=60))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "click 20 20" and c["target"] == dict(x=20, y=20, display=7)
            await ack(ws, c)
            await asyncio.wait_for(s.job, 1)
            # Outside the frame: no click, a plain-words error.
            await send(ws, "input.text.append", text="click", pointer=dict(x=10, y=10))
            assert "pointer" in (await until(ws, "error", code="instant"))["message"]
            await asyncio.wait_for(s.job, 1)
            # A client refusal ends the instant task with its reason.
            await send(ws, "input.text.append", text="open Nonexistent App")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == 'open "Nonexistent"'
            await ack(ws, c, ok=False, error="open_not_found")
            assert "no app or folder" in (await until(ws, "error", code="instant"))["message"]

    asyncio.run(run())


@pytest.mark.parametrize("change", ["app", "omitted", "bundle", "held", "mode", "stop", "input", "external", "refused"])
def test_only_an_uninterrupted_user_scroll_can_repeat(monkeypatch, change):
    NoNetwork(monkeypatch)

    async def run():
        async with client("drive") as (ws, s):
            front = dict(held=[], frontmost_app="Notes", frontmost_bundle="example.notes")
            await send(ws, "client.state", **front)
            await send(ws, "input.text.append", text="scroll down", replay=change == "external")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, c, ok=change != "refused", error="stale_target" if change == "refused" else None)
            if change != "refused":
                await scroll_frame(ws)
            await asyncio.wait_for(s.job, 1)
            if change in ("external", "refused"):
                assert s.last_scroll is None
                return
            assert s.last_scroll is not None
            if change == "input":
                await send(ws, "input.text.append", text="next tab")
                await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
                await asyncio.wait_for(s.job, 1)
            elif change == "mode":
                await s.call("set_mode", mode="dry-run")
                await s.call("set_mode", mode="drive")
            elif change == "stop":
                await s.stop()
            else:
                data = {
                    "app": dict(front, frontmost_app="Mail"),
                    "omitted": dict(held=[]),
                    "bundle": dict(front, frontmost_bundle="other.notes"),
                    "held": dict(front, frames_held="hidden"),
                }[change]
                await s.receive(json.dumps(dict(type="client.state", data=data)))
                if change == "omitted":
                    assert not s.state.get("frontmost_app")
                await s.receive(json.dumps(dict(type="client.state", data=front)))
            assert s.last_scroll is None

    asyncio.run(run())


@pytest.mark.parametrize("change", ["app", "crop"])
def test_repeat_rechecks_the_app_after_the_gate(monkeypatch, change):
    NoNetwork(monkeypatch)

    async def run():
        async with client("drive") as (ws, s):
            await send(ws, "client.state", frontmost_app="Notes", held=[])
            await send(ws, "input.text.append", text="scroll up")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await scroll_frame(ws)
            await asyncio.wait_for(s.job, 1)
            assert s.last_scroll
            label = s.label

            async def switch_at_post(value):
                if value == "Working":
                    if change == "app":
                        s.state["frontmost_app"] = "Mail"
                    else:
                        s.media(frame(19))
                        s.ring.newest().meta.update(display=7, region=[101, 50, 64, 48])
                await label(value)

            monkeypatch.setattr(s, "label", switch_at_post)
            await send(ws, "input.text.append", text="again")
            assert "changed" in (await until(ws, "error", code="instant"))["message"]
            await asyncio.wait_for(s.job, 1)
            assert s.last_scroll is None and len(s.acted) == 1

    asyncio.run(run())


@pytest.mark.parametrize(
    "mode, text",
    [(m, text) for m in ("drive", "background") for text in ("refresh", "press tab", 'type "test"')]
    + [("drive", "click")],
)
@pytest.mark.parametrize(
    "when", ["before_start", "before_post", "changed_back", "bundle", "instance", "keys", "unchanged", "modifier"]
)
def test_direct_input_stays_on_the_app_that_matched_the_request(monkeypatch, text, when, mode):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client(mode) as (ws, s):
            front = dict(frontmost_app="Safari", frontmost_bundle="com.apple.Safari", front_revision=4)
            if mode == "background":
                front["keys_front"] = True

            async def state(**changes):
                await s.receive(json.dumps(dict(type="client.state", data=front | changes)))

            await state()
            label = s.label

            async def at_post(value):
                if value == "Working":
                    if when in ("before_post", "changed_back"):
                        await state(frontmost_app="Mail", frontmost_bundle="com.apple.mail")
                    if when == "changed_back":
                        await state()
                    if when == "bundle":
                        await state(frontmost_bundle="other.safari")
                    if when == "instance":
                        await state(front_revision=5)
                    if when == "modifier":
                        await state(held=["cmd"])
                    if when == "keys":
                        await state(keys_front=False)
                        await state()
                    if when == "unchanged":
                        await state(pointer=dict(x=101, y=54))
                await label(value)

            monkeypatch.setattr(s, "label", at_post)
            await s.start(text, user=True, point=dict(x=110, y=60))
            if when == "before_start":
                await state(frontmost_app="Mail")
            async with asyncio.timeout(1):
                while True:
                    event = json.loads(await ws.recv())
                    if event["type"] == "computer.commands":
                        assert when == "unchanged"
                        cmd = event["data"]["cmds"][0]
                        assert cmd.get("front_revision") == 4
                        await ack(ws, cmd)
                        break
                    if event["type"] == "error":
                        assert when != "unchanged"
                        assert "changed" in event["data"]["message"]
                        break
                await s.job
            assert len(s.acted) == (when == "unchanged") and not s.pending

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("words", ["click", "double click", "right click", "scroll down", "press tab"])
@pytest.mark.parametrize("pinned", [True, False])
def test_only_a_direct_spoken_gesture_echoes_its_recording(monkeypatch, words, pinned):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("dry-run", stt=f"fake:{words}", capabilities=["point.window"]) as (ws, s):
            data = dict(pointer=dict(x=110, y=60)) if pinned else {}
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x20" * 24000)
            await ws.send(json.dumps(dict(type="input.audio.end", id="spoken", data=data)))
            if not pinned and "click" in words:
                assert "pointer" in (await until(ws, "error", code="instant"))["message"]
                assert not s.acted
                return
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c.get("point_id") == ("spoken" if words != "press tab" else None)
            await ack(ws, c)
            await until(ws, "task.updated", state="done")
            await send(ws, "input.text.append", text="scroll down")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert "point_id" not in c and c["line"] == "scroll 64 48 0 360"
            await ack(ws, c)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("token", [None, "", 12, "r" * 129])
def test_a_missing_recording_id_cannot_turn_a_bound_scroll_into_an_unbound_one(monkeypatch, token):
    NoNetwork(monkeypatch)

    async def run():
        async with client("dry-run", stt="fake:scroll down", capabilities=["point.window"]) as (ws, s):
            await s.listen(b"\x00\x20" * 24000, point=dict(x=110, y=60), request_id=token)
            assert not s.acted and s.job is None
            assert "point" in (await until(ws, "error", code="audio"))["message"].lower()

    asyncio.run(run())


def test_scroll_outside_the_display_cannot_fall_back_to_the_center(monkeypatch):
    NoNetwork(monkeypatch)

    async def run():
        async with client("dry-run", stt="fake:scroll down", capabilities=["point.window"]) as (ws, s):
            await s.listen(b"\x00\x20" * 24000, point=dict(x=164, y=60), request_id="edge")
            assert "pointer" in (await until(ws, "error", code="instant"))["message"].lower()
            assert not s.acted

    asyncio.run(run())


def test_spoken_click_lands_at_the_pointer_from_push_to_talk(monkeypatch):
    """Voice: synthesized PCM and a fake recognizer, never the microphone."""
    NoNetwork(monkeypatch)

    async def run():
        async with client("dry-run", stt="fake:click") as (ws, s):
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 1200)  # a square wave, not silence
            await send(ws, "input.audio.end", pointer=dict(x=132, y=74))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "click 64 48" and c["mode"] == "dry-run"
            await ack(ws, c)
            await until(ws, "task.updated", title="click", state="done")

    asyncio.run(run())


def test_unmatched_text_still_goes_to_the_model(monkeypatch):
    built = []

    class Planner:
        name = "fake:test"
        timing = None

        async def stream(self, *a, **kw):
            yield 'done "ok"\n'

    def provider(*args, **kwargs):
        built.append(args[0])
        return Planner()

    monkeypatch.setattr("letitcook.server.session.get_provider", provider)
    monkeypatch.setenv(
        "OPENAI_API_KEY", "test-key"
    )  # stand-in planner: no real key, but a task's start checks that one is set (missing_key)

    async def run():
        async with client("dry-run", decider="fake") as (ws, s):
            await send(ws, "input.text.append", text="find the cheapest flight")
            await until(ws, "computer.label.updated", label="Thinking")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])  # the model's done line
            await asyncio.wait_for(s.job, 3)
            # "again" with no scroll in the last 15 s is not instant either.
            await send(ws, "input.text.append", text="again")
            await until(ws, "computer.label.updated", label="Thinking")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await asyncio.wait_for(s.job, 3)

    asyncio.run(run())
    assert built == ["openai:gpt-6-luna", "openai:gpt-6-luna"]


@pytest.mark.parametrize(
    "request_text, expected_line, refusal, expected_err",
    [
        ("open Nonexistent App", 'open "Nonexistent"', "open_not_found", "no app or folder"),
        ("open example.com", 'open "https://example.com"', "open_not_found", "no app or folder"),
        # Public #923 with the lead's rule: an app name with a spoken full
        # stop stays an app, and a host keeps its https link.
        ("Open Notes.", 'open "Notes"', "open_not_found", "no app or folder"),
        ("Open Amazon.com.", 'open "https://Amazon.com"', "open_not_found", "no app or folder"),
        ("open YouTube", 'open "YouTube"', "off_target_app", "only acts in its target app"),
    ],
)
def test_open_refusals_stay_instant_and_never_call_planner(
    monkeypatch, request_text, expected_line, refusal, expected_err
):
    net = NoNetwork(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    async def run():
        async with client("background", decider="fake") as (ws, s):
            await send(ws, "input.text.append", text=request_text)
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == expected_line
            await ack(ws, c, ok=False, error=refusal)
            err = await until(ws, "error", code="instant")
            assert expected_err in err["message"]
            await until(ws, "computer.label.updated", label="Listening")
            await asyncio.wait_for(s.job, 3)
            assert s.stopped

    asyncio.run(run())
    assert net.calls == []
