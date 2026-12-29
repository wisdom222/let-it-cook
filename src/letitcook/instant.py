"""Instant commands: a small English, Spanish and Chinese grammar matched before any model call.

    open <app or folder>       -> open "<name>"
    open <pane> settings       -> a verified System Settings page on the paired Mac
    open <app> and <app>       -> one open per distinct known Mac app
    switch to <known app>      -> open "<name>" when the Mac can verify activation
    scroll up|down [N]         -> scroll X Y 0 DY   (N notches of 3 lines, default 3)
    scroll down a [full] page | page down | scroll up 2 pages | half a page
                               -> scroll X Y 0 DY   (a page is 85% of the frame height)
    next tab | previous tab    -> press control+tab | press control+shift+tab
    zoom in | zoom out         -> press cmd+= | press cmd+-
    find | open the find bar | go back | go forward | reload | new tab | undo
    (and Spanish: buscar en esta página, atrás, adelante, recargar, nueva pestaña, deshacer)
                               -> press cmd+f | cmd+[ | cmd+] | cmd+r | cmd+t | cmd+z
                                  except undo, require a browser or the Mac's Find menu
    press <key chord>          -> press <chord>
    press Save | 点击保存       -> press #N on a unique button in the shared app
    click | double click | right click   -> at the pointer
    type <text>                -> type "<text>"
    again | a little more      -> within 15 s of a scroll: the same scroll
                                  (a little more: half of it)
    another page | one more page -> the same scroll again within 15 s, else one page down

A match becomes ordinary command lines. The session runs them through the
safety gate and its mode (dry-run, background, drive) exactly like lines a
model wrote. Anything else, including a phrase that only looks like one of
these ("open the settings and turn on dark mode", "type a reply to Anna"),
returns None and goes to the model as before. No model, network or key is
needed for a match.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import quote_plus

from .act.keys import MODIFIERS, format_combo, parse_combo
from .act.mapping import Mapping, coordinates
from .commands import MAX_TYPE_CHARS, element_name, element_names, quote
from .commands import MAX_OPEN_CHARS as MAX_LINK_CHARS
from .mac_apps import FOLDERS, MAC_APPS as _MAC_APPS, SETTINGS_PANES, open_kind
from .open_links import instant_link, link_error
from .decide.local import risky
from .redact import private_text, retainable
from .safety.gate import FAST_INPUT_ROLES, SafetyGate, fast_name_ok, plain_line

REPEAT_WINDOW_S = 15.0
NOTCH_PX = 120  # one scroll notch: 3 lines of 40 px in screenshot space
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 30
MAX_OPEN_CHARS = 60
PAGE_FRACTION = 0.85  # a page: this much of the frame height, so a little context stays
MAX_PAGES = 10

# Words that make a phrase a task for the model rather than an instant command.
_TASKY = re.compile(
    r"\b(and|then|or|but|not|instead|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?]",
    re.I,
)
_ARTICLE = re.compile(r"^(a|an|the|my|some|this|that|new)\b", re.I)
_OPEN_NAME = re.compile(r"^[\w .'&+~/-]+$")
_POLITE = re.compile(r"^(?:please\s+|(?:hey\s+)?let\s+it\s+cook[,\s]+|can you\s+|could you\s+)+", re.I)
# For trailing words (also app, folder and key below), match only the last
# separator and strip the rest. On a miss, \s+ retries at every space in a run.
_PLEASE_SUFFIX = re.compile(r"\splease[.!]*$", re.I)
# Match lowercase commands. Unicode re.I would also match dotless ı in
# “right” or “in”, changing the button or even reversing the zoom.
_SCROLL = re.compile(
    r"^scroll\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:times|notches|steps|lines))?|\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more))?$"
)
_DIGITS = {
    alias: digit
    for digit, han, word in zip(
        "0123456789", "零一二三四五六七八九", "zero one two three four five six seven eight nine".split(), strict=True
    )
    for alias in (digit, han, word)
}
# Speech can join the number to the preceding word ("press7"). A Chinese
# request must explicitly name a digit or a key. Never parse a partial number.
_DIGIT_KEY = re.compile(
    r"press(?:\s+the)?(?:\s+number)?(?:\s+([a-z]+)|\s*([0-9]))(?:\s+key)?"
    r"|按下?\s*(?:[数數]字\s*(\S)(?:\s*[键鍵])?|(\S)\s*[键鍵])"
)
_PAGE_SCROLL = re.compile(
    r"^(?:scroll|go|move)\s+(up|down)\s+(?:by\s+)?"
    r"(?:(half)\s+(?:a\s+|of\s+a\s+)?|(a|one|two|three|four|five|\d{1,2})\s+(?:full\s+|whole\s+|entire\s+)?)"
    r"(?:page|screen)s?$"
)
_PAGE_KEY = re.compile(r"^page\s+(up|down)$")
_ANOTHER_PAGE = re.compile(r"^(?:another|one\s+more|next)\s+(?:full\s+)?(?:page|screen)$|^another(?:\s+one)?$")
_TAB = re.compile(r"^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(next|previous|prev)\s+tab$")
_ZOOM = re.compile(r"^zoom\s+(in|out)$")
_CLICK = re.compile(r"^(?:(double|right)[\s-]+)?click(?:\s+(?:here|there|it|that))?$")
# Common app shortcuts, English and Spanish, by exact phrasing only: anything
# longer ("find Jev on this page", "go back to the inbox") goes to the model.
# Each is one key chord, so nothing is typed and no text field is involved.
_SHORTCUT_PHRASES = {
    "find_bar": r"(?:open|show)\s+(?:the\s+)?find(?:\s+bar)?|abr[ea]\s+(?:la\s+)?barra\s+de\s+b[uú]squeda",
    "find": r"find|find\s+(?:on|in)\s+(?:this\s+|the\s+)?page|search\s+(?:on\s+)?(?:this|the)\s+page"
    r"|buscar\s+en\s+(?:la|esta)\s+p[aá]gina",
    "back": r"(?:go\s+)?back|go\s+back\s+a\s+page|(?:ir\s+)?atr[aá]s|vuelve\s+atr[aá]s|volver(?:\s+atr[aá]s)?|regresar",
    "forward": r"go\s+forward|(?:ir\s+)?adelante|avanzar",  # a bare "forward" could mean an email
    "reload": (
        r"(?:reload|refresh)(?:\s+(?:the|this)\s+page)?"
        r"|(?:recarga|recargar|actualiza|actualizar)(?:\s+(?:la|esta)\s+p[aá]gina)?"
    ),
    "new_tab": r"(?:open\s+)?(?:a\s+)?new\s+tab|(?:abr[ea]\s+)?(?:una\s+)?nueva\s+pesta[nñ]a",
    "undo": r"undo(?:\s+(?:that|it|this))?|deshac(?:er|e)(?:\s+eso)?",
}
_SHORTCUT = re.compile("^(?:" + "|".join(f"(?P<{name}>{rx})" for name, rx in _SHORTCUT_PHRASES.items()) + ")$", re.I)
# These keys mean something else outside a browser: cmd+r is Run in Xcode and
# Reply in Mail, cmd+[ outdents in code editors, cmd+t opens the Fonts panel
# in Mail, cmd+f finds in the source. Only the Mac can offer a document
# Find menu in place of the browser shortcut. Undo is global.
_SHORTCUT_KEYS = {"back": "[", "forward": "]", "find": "f", "reload": "r", "new_tab": "t", "undo": "z"}
BROWSER_ONLY = frozenset(_SHORTCUT_KEYS) - {"undo"}
# Exact names and release channels. A browser helper or installer is a
# separate app. The Mac also checks the actual key recipient at dispatch.
_BROWSER_NAMES = frozenset(
    "chrome|edge|arc|orion|zen|zen browser|duckduckgo|librewolf|tor browser|mullvad browser|waterfox|floorp|"
    "vivaldi|sigmaos|dia|comet|thorium|yandex|whale|naver whale|safari|safari technology preview|chromium|"
    "google chrome|google chrome beta|google chrome dev|google chrome canary|"
    "microsoft edge|microsoft edge beta|microsoft edge dev|microsoft edge canary|"
    "brave|brave beta|brave nightly|brave browser|brave browser beta|brave browser nightly|"
    "firefox|firefox beta|firefox developer edition|firefox nightly|firefox esr|"
    "mozilla firefox|mozilla firefox beta|mozilla firefox developer edition|mozilla firefox nightly|mozilla firefox esr|"
    "opera|opera gx|opera beta|opera developer".split("|")
)


def is_browser(app: str | None) -> bool:
    """True when `app` (a reported or target app name) is a known web browser."""
    if not isinstance(app, str):
        return False
    return " ".join(app.lower().split()).removesuffix(".app").rstrip() in _BROWSER_NAMES


_REPEAT = re.compile(
    r"^(?:(again|once\s+more|one\s+more\s+time|keep\s+going|keep\s+scrolling|scroll\s+more|more)"
    r"|((?:a\s+)?(?:little|tiny|bit|wee)(?:\s+bit)?\s+more))$"
)


class InstantError(ValueError):
    """A matched command that cannot run here; the message is for the user."""


class Unverified(InstantError):
    """Delivered once. The view did not prove the requested effect."""


class TargetChanged(InstantError):
    def __init__(self):
        super().__init__("Target changed. Please ask again.")


@dataclass(frozen=True, slots=True)
class Intent:
    kind: str  # open | settings | switch | scroll | press | click | type | repeat | element | read
    text: str = ""  # app name, label or literal text to type
    keys: tuple[str, ...] = ()
    dx: int = 0
    dy: int = 0
    button: str = "left"
    count: int = 1
    table: str = ""  # element ids only have meaning in this exact table
    control_label: str = ""
    controls: tuple[int, ...] = ()  # one control, or field then submit button
    bare_button: bool = False  # "Press Save" omits the role, so other roles can collide
    scale: float = 1.0  # repeat: 1 = again, 0.5 = a little more
    pages: float = 0.0  # scroll: signed pages (down > 0); plan() turns it into pixels of the frame
    browser: bool = False  # a browser phrase, as distinct from an explicit key chord
    menu: str | None = None  # require a native Mac menu item, never type the chord
    tab_action: str | None = None  # next, previous or new, never an explicit key chord
    point_id: str | None = None  # the Mac retains the window for this push-to-talk request
    also: tuple[str, ...] = ()  # further named apps in the same request
    site: tuple[str, str] | None = None  # fixed search endpoint and the literal to review

    def resolve(self, table, *, typed=""):
        """Recheck the same named controls, without parsing speech again."""
        wanted = ("field", "button") if len(self.controls) == 2 else ("field",) if self.text else ("button",)
        return table and named_controls(table, self.control_label, wanted, typed, bare=self.bare_button)

    @property
    def gesture(self) -> bool:
        return self.kind in ("click", "scroll", "repeat")

    @property
    def opens_app(self) -> bool:
        return self.kind in ("switch", "open") and open_kind(self.text) == "app"

    @property
    def shortcut_effect(self) -> tuple[str, str] | None:
        if self.menu == "save":
            return "save", "clean"
        if self.menu == "find" or self.browser and self.keys == ("cmd", "f"):
            return "find", "focused"
        return ("tab", self.tab_action) if self.tab_action else None

    @property
    def review_key(self) -> str | None:
        """Speech can confuse End, N and Send, or a longer number with a digit."""
        if len(self.keys) == 1:
            key = self.keys[0]
            if key == "end" or (len(key) == 1 and key.isalnum()):
                return key
        return None

    def press_review(self, table) -> str | None:
        """Speech can also reverse 上一步 and 下一步 in a complete sentence."""
        if key := self.review_key:
            return f"Press the {key.upper()} key?"
        if table and not self.text and (other := _OPPOSITE.get(self.control_label.casefold())):
            if table.truncated or any(
                el["role"] == "AXButton" and element_name(el).casefold() == other for el in table.elements.values()
            ):
                return f"Press “{self.control_label}”?"
        return None


_QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’", "「": "」"}


def _quoted(s: str) -> str | None:
    s = s.strip()
    if len(s) < 2 or _QUOTES.get(s[0]) != s[-1]:
        return None
    # Only one literal. In-word apostrophes belong to the text.
    body = s[1:-1]
    if re.search(r'["“”‘「」]', body):
        return None
    if s[0] in "'‘" and re.search(r"(?<![A-Za-z])['’]|['’](?![A-Za-z])", body):
        return None
    return body


# Match the whole gesture. Never rewrite dictated text, app names or control labels.
_ROLL = r"(?:[滚滾][动動]?|[捲卷][动動])"
_PAGE = r"(?:[页頁]|[个個](?:[页頁]面|屏幕|[螢荧]幕))"
_ZH_SCROLL = re.compile(rf"[向往]([上下])(?:(?:翻|{_ROLL})([一半]){_PAGE}|{_ROLL}(一[点點][儿兒]?)?)")
_HERE = r"(?:这里|這[裡裏])"
_SINGLE = r"(?:点击|點擊|单击|單擊|[点點](?:一下|按))"
ZH_CLICK = rf"(?:{_SINGLE}|按一下)"
_ZH_CLICK_HERE = re.compile(
    rf"(?:(?P<right>右[键鍵])?(?:{_SINGLE}{_HERE}?|按一下{_HERE})|[点點]{_HERE}"
    rf"|(?P<double>(?:双击|雙擊){_HERE}?|[点點按][两兩]下{_HERE}))"
)
_CLICKS = {None: Intent("click"), "double": Intent("click", count=2), "right": Intent("click", button="right")}
_CHINESE = {
    phrase: action
    for action, alternatives in {
        "again": "再来一次 再來一次",
        "a little more": "再滚一点 再滾一點 再捲一點",
        "next tab": "下一个标签页 下一個標籤頁 下一個分頁",
        "previous tab": "上一个标签页 上一個標籤頁 上一個分頁",
        "new tab": "新建标签页 新建標籤頁 新增分頁",
        "zoom in": "放大",
        "zoom out": "缩小 縮小",
        "undo": "撤销 撤銷",
        "find": "在页面中查找 在頁面中查找 在網頁中尋找",
        "go back": "返回上一页 返回上一頁",
        "go forward": "前进一页 前進一頁",
        "reload": "刷新页面 刷新頁面 重新整理頁面",
    }.items()
    for phrase in alternatives.split()
}
_SWITCH = re.compile(r"switch\s+to\s+(?:the\s+)?|切[换換]到\s*")
_PANE = re.compile(r"open (?:the )?(.{1,32}) settings|(?:[帮幫]我)?(?:打[开開]|[开開][启啟]) ?(.{1,32}?) ?[设設][置定]")
_APP_SUFFIX = re.compile(r"(?:\sapp(?:lication)?|[应應]用(?:程序|程式)?)$", re.I)
_ZH_FOLDER = re.compile(r"(?:音[乐樂]|下[载載])\s*(?:文件|[资資]料)[夹夾]")
_ZH_TASK = re.compile("然[后後]|[并並]且|再[点點按]|[，、；。！？]")
_ZH_FIND = re.compile(
    r"(?:帮我|幫我)?(?:打开|打開|开启|開啟|显示|顯示)(?:查找|寻找|尋找)(?:栏|欄|列|框|窗口|视窗|視窗|对话框|對話框|功能)"
)


SAVE_DOCUMENT = Intent("press", keys=("cmd", "s"), menu="save")
_SAVE = re.compile(
    r"save (?:this|the current) (?:document|file)|guarda (?:este documento|este archivo)|"
    r"(?:帮我|幫我)?(?:保存|存储|儲存)(?:当前|當前|目前|这份|這份|这个|這個)(?:文档|文檔|文件)"
)


_EDIT_SAVE = re.compile(
    r"(?:(?:type|write|edit|change|update|replace|append|insert|add|remove|escribe|cambia|reemplaza) |"
    r"(?:[帮幫]我)?(?:输入|輸入|写入|寫入|把|将|將|修改|更改|添加|替[换換]|新增))"
    r".+(?:\b(?:and|then|y) |并|並|然后|然後)(?:" + _SAVE.pattern + ")"
)


# Match only a named, top-level setting in the current editor. Preserve case in both names.
_JSON_FILE = r"(?P<file>[\w-][\w.-]{0,95}\.json)"
_JSON_KEY = r"""(?P<q>["'`]?)(?P<key>[\w.-]{1,96})(?P=q)"""
_JSON_VALUE = r"(?P<value>true|false|0|-?[1-9][0-9]{0,17})"
_JSON_EDIT = (
    re.compile(rf"(?:set|change) {_JSON_KEY} to {_JSON_VALUE} in {_JSON_FILE} and save(?: it)?", re.I),
    re.compile(
        rf"(?:把|将|將) *{_JSON_FILE} *(?:中|里|裡)的 *{_JSON_KEY} *(?:改|[设設])[为為] *{_JSON_VALUE} *[并並](?:保存|儲存)",
        re.I,
    ),
)


def json_edit(text: str) -> dict[str, str] | None:
    if ".json" in text.lower():
        request = _request(text).rstrip(".!。！")
        for pattern in _JSON_EDIT:
            if match := pattern.fullmatch(request):
                return {"file": match["file"], "key": match["key"], "value": match["value"].lower()}
    return None


def ends_with_save(text: str) -> bool:
    """Only veto a premature finish. The planner must still request the save."""
    return bool(_EDIT_SAVE.fullmatch(_request(text).rstrip(".!。！").lower()))


def _request(text):
    return re.sub(r"^[请請]\s*(?=[\u3400-\u9fff])", "", _POLITE.sub("", text.strip()))


def _switch(text: str) -> str | None:
    """A switch must name an exact app, never a file, address or folder."""
    text = text.lower()
    if m := _SWITCH.match(text):
        return _MAC_APPS.get(_APP_SUFFIX.sub("", text[m.end() :]).rstrip())
    return None


def _app_list(text: str) -> Intent | None:
    """Require an explicit conjunction. Dictation can insert a comma at a correction."""
    names = " ".join(text.lower().split())
    if len(names) > MAX_OPEN_CHARS or not re.search(r" and |[和与與、]|以及", names):
        return None
    if ", and " in names and names.count(",") < 2:
        return None
    apps = tuple(_MAC_APPS.get(n.strip()) for n in re.split(r",? and |,|以及|[和与與、]", names))
    if 2 <= len(apps) <= 4 and all(apps) and len(set(apps)) == len(apps):
        return Intent("open", text=apps[0], also=apps[1:])
    return None


# A missing or misheard conjunction can only rule out an action. Keep real
# product names like Safari Technology Preview intact.
_APP = "(?:" + "|".join(map(re.escape, _MAC_APPS)) + ")"
_UNCLEAR_APPS = re.compile(rf"{_APP}(?:.?| and| \S+ ){_APP}")
# A quiet "no" can disappear between two complete app requests. Require
# a join such as "and" or "然后" before treating them as consecutive actions.
_LAUNCH = rf"(?:(?:open (?:up )?|switch to )(?:the )?|(?:[帮幫]我)?(?:打[开開]|[开開][启啟]|切[换換]到) ?){_APP}"
_RESTART = re.compile(rf"{_LAUNCH}[ ,，.。]*(?:an |end |不|改[为為]|[别別])?{_LAUNCH}(?: instead)?", re.I)
_AFTER_LAUNCH = re.compile(
    rf"{_LAUNCH}(?:(?: app(?:lication)?)?,? (?:and (?:then )?|then )"
    r"(?:search|type|write|paste|calculate|compute|add|subtract|multiply|divide)\b"
    r"|[，,]? ?(?:[并並再]|然?[后後])? ?(?:[帮幫]我)?(?:搜[索寻尋]|[输輸]入|[写寫]入|粘贴|貼上|[计計]?算))",
    re.I,
)


def needs_app_input(text: str) -> bool:
    """A launch alone cannot establish that an explicit second action ran."""
    s = " ".join(_request(text).lower().split())
    return bool(
        _AFTER_LAUNCH.match(s)
        and not re.search(r"\b(if|unless|when|until|otherwise)\b|如果|若|除非|仅当|僅當|否[则則]", s)
    )


_NO_SCREEN = re.compile(
    r"(?:^|[.?!,，。？！] ?)(?:(?:please )?(?:no screenshots?\b|(?:without (?:looking at|using|reading)|"
    r"(?:don['’]t|do not) (?:look at|use|read)) (?:my |the )?screen\b)|[请請]?(?:不(?:用|需要|要)?|"
    r"[无無][需须須]|[别別])(?:截[图圖屏]|(?:查?看|[读讀]取?)(?:我的?)?(?:[电電][脑腦])?(?:屏幕?|[螢荧]幕)))"
)
_REFERENCE = re.compile(
    r"\b(?:this|that|these|those|it|here|there|i|we|my|our|your|current|now|today|selected|highlighted|open|"
    r"screen|window|page|file|selection|button|label|field|pointer|cursor|mouse|above|below|last|previous|next|"
    r"wrong|error|shown|left|right|top|bottom|being)\b|^(?:what|who)(?: is|['’]s) \w+(?:ed|ing)$"
    r"|[这這那我你您选選]|屏幕|[螢荧]幕|窗[口戶]|[页頁]面|[当當]前|[现現]在|[刚剛]才|今天|文件|檔案|按[钮鈕]|[标標][签籤]"
    r"|[错錯][误誤]|高亮|桌面|[图圖][标標示]|[左右][上下]?角|下一步|^(?:[查搜在把用]|打[开開]|[输輸]入|[点點][击擊]|[发發]送|[删刪]除|[帮幫])"
)


def plain_question(text: str) -> bool:
    """Only self-contained questions and explicit requests to leave the screen out."""
    s = " ".join(_request(text).casefold().split()).rstrip("。.!！?？")
    if _NO_SCREEN.search(s):
        # A directive inside a typing or search literal is part of the requested text.
        return not s.startswith(("type ", "输入", "輸入", "在搜索框", "在搜尋框"))
    s = re.sub(r"^[问問][，,]? *", "", s)
    if len(s) > 90 or "\n" in text.strip() or _REFERENCE.search(s) or _ZH_TASK.search(s):
        return False
    if re.fullmatch(r"what does [\w -]+ stand for|how many [\w -]+ are in (?:an? )?[\w-]+", s):
        return True
    if _TASKY.search(s):
        return False
    number = r"[\d一二三四五六七八九十百零]{1,12}"
    return bool(
        re.fullmatch(
            r"(?:what (?:is|are)|what['’]s|who (?:is|was)|define|how do) (?!the (?![\w -]+ of ))[\w '’-]{2,64}"
            r"|explain [\w-]{2,64}"
            r"|what does [\w -]+ mean|(?:什[么麼]是|解[释釋](?:一下)?)[\w -]{2,48}|[\w -]{2,48}是什[么麼](?:意思)?"
            r"|[\w -]*[为為]什[么麼][\w -]{2,48}"
            rf"|(?:how much is |what is |[计計]算)?{number} ?(?:[+*/×÷加减減乘除-]|times|plus|minus|divided by) ?{number}"
            r"(?: ?等[于於] ?(?:几|幾|多少))?",
            s,
        )
    )


def expects_reply(text: str) -> bool:
    """A reason to keep planning before an answer, never permission to act."""
    return bool(
        re.match(
            r"(?:what|which|who|where|when|why|how|explain|describe)\b"
            r"|(?:[这這那]|[现現]在|[当當]前|屏幕|[螢荧]幕|[选選]中).{0,60}(?:[几幾哪]|多少|什[么麼]|怎[么麼])",
            _request(text),
            re.I,
        )
        or point_question(text)
        or label_request(text)
        or plain_question(text)
    )


def point_question(text: str) -> str | None:
    """A single identification or explanation. Never infer an action from a point."""
    s = re.sub(r"^[问問][，,]? *", "", _request(text).casefold().rstrip("。.!！?？"))
    if ("label" in s or "标签" in s or "標籤" in s) and label_request(text) == Intent("read"):
        return "label"
    en = r"(?:this|that)(?: (?:button|icon|control|symbol))?"
    zh = r"(?:[这這那][个個]?(?:按[钮鈕]|[图圖][标標示]|控件|符[号號])?)"
    if re.fullmatch(
        rf"what(?: is|['’]s) (?:{en}(?: called)?|under the (?:cursor|pointer))|what am i pointing at"
        rf"|{zh}(?:是|叫)什[么麼](?:名字)?|光[标標]指[着著]什[么麼]",
        s,
    ):
        return "name"
    if re.fullmatch(
        rf"what does {en} (?:do|mean)|what(?: is|['’]s) {en} for|explain {en}"
        rf"|{zh}(?:有什[么麼]用|是?(?:用[来來])?(?:做什[么麼]|[干幹]嘛)的?|是什[么麼]意思)|解[释釋](?:一下)?{zh}",
        s,
    ):
        return "help"
    return None


def label_request(text: str) -> Intent | None:
    """Exact read-only requests. An empty label requires an explicit point."""
    s = _request(text).rstrip("。.!！?？")
    m = re.fullmatch(
        r"read (?:the )?([\w -]{2,50}) label|what does (?:the )?([\w -]{2,50}) label say"
        r"|(?:[读讀](?:一下)?|朗[读讀])([\w -]{2,50}?)(?:标签|標籤)"
        r"|([\w -]{2,50}?)(?:标签|標籤)(?:写了什么|寫了什麼)",
        s,
        re.I,
    )
    if not m:
        return None
    name = next(filter(None, m.groups())).strip().casefold()
    if name in {"this", "that", "这个", "那个", "这里的", "這個", "那個", "這裡的"}:
        return Intent("read")
    if not fast_name_ok(name) or _TASKY.search(name) or _ZH_TASK.search(name):
        return None
    return Intent("read", text=name)


def requested_checkbox(text, table):
    """Bind a state check to a visible name. Never dispatch an action from this match."""
    if not table:
        return None
    m = re.fullmatch(
        r"(?:(turn on |switch on |enable |[开開][启啟]|[启啟]用|勾[选選])"
        r"|(turn off |switch off |disable |[关關][闭閉]|[停禁]用|取消勾[选選]))(.+)",
        _request(text).casefold().rstrip(".!。！?？"),
    )
    if not m or not (name := m[3].strip()):
        return None
    labels = {_SEPARATORS.sub(" ", name)}
    rows = [
        e
        for e in table.elements.values()
        if e["role"] == "AXCheckBox" and _label_matches(e, labels, ("title", "label"))
    ]
    if rows:
        row = rows[0]
        clear = len(rows) == 1 and row.get("value") in ("0", "1") and _visible(row, table) and table.unobstructed
        return row if clear else None, dict(row, value="1" if m[1] else "0")


def _visible(el, table):
    return (
        el.get("enabled") is not False
        and not el.get("inexact")
        and 0 <= el["x"] < el["x"] + el["w"] <= table.width
        and 0 <= el["y"] < el["y"] + el["h"] <= table.height
    )


def visible_control(el, table):
    if not _visible(el, table):
        return False
    if el["role"] in FAST_INPUT_ROLES:
        return SafetyGate.fast_field(el)
    return all(fast_name_ok(n) for n in element_names(el))


_SEPARATORS = re.compile(r"[-_ ]+")


def _label_matches(el, names, keys=("title", "label", "id")):
    for key in keys:
        if name := el.get(key):
            if "-" in name or "_" in name or "  " in name:
                name = _SEPARATORS.sub(" ", name)
            if name.casefold() in names:
                return True
    return False


def read_value(label, table, point=None):
    """Read one current static AX value. Neither the name nor value is a command."""
    if not table or not table.unobstructed:
        return None

    if label:
        names = {label, label + " label", label + "标签", label + "標籤"}
        hits = (e for e in table.elements.values() if e["role"] == "AXStaticText" and _label_matches(e, names))
    elif point is not None:
        hits = (e for _, e in table.covering(*point) if e["role"] == "AXStaticText")
    else:
        return None
    hit = next(hits, None)
    if not hit or next(hits, None) is not None or not visible_control(hit, table):
        return None
    return readable_text(hit.get("value"))


def readable_text(value):
    if value and len(value) <= 160 and plain_line(value) and fast_name_ok(value) and retainable(value):
        return value


_FIELD = re.compile(
    r"type (.{1,162}) into (?:the )?search (?:field|box)(,? then (?:press|click) (?:the )?search button)?"
    r"|在(搜索|搜尋)框[输輸]入(.{1,162}?)(?:[，,]?然[后後](" + ZH_CLICK + r"\3按[钮鈕]))?",
    re.I,
)


# After the first argument, these can be a change of mind. ASR often
# drops commas. Never treat the whole unquoted correction as a literal.
_REVISION = re.compile(
    r"(?<=[\s,.;!?])(?:no|actually|i\s+mean|never\s*mind|cancel(?:l?ed| that| it)|then cancel$)\b"
    r"|不[对對]|算了|(?:等等|等一下|[别別][点點])$|先[别別]|然[后後]取消$|不[，,]?停下",
    re.I,
)
_NEGATED = re.compile(r"(?:don['’]t|do not|never)\s+|先?(?:不要|[别別勿])\s*", re.I)
# Dictation can fuse a correction into "press79" or "press 7 I mean8".
_KEY_NUMBERS = re.compile(r"(?:press|按下?[数數]字) ?\d(?:\d* (?:(?:i )?mean ?|or )?)?\d+(?: key|[键鍵])?", re.I)
# Reuse the first syllables of supported gestures when a cancellation survives but the target is clipped.
_GESTURES = "向上 向下 往上 往下 右键 右鍵 双击 雙擊 单击 單擊".split()
_ACTION_START = {p[:n] for p in (*_CHINESE, *_GESTURES) for n in (1, 2)} | set(
    "搜索 搜尋 输入 輸入 关闭 關閉 打开 打開 開啟 切换 切換".split()
)


def _action_phrase(s: str) -> bool:
    # Only used to pause a recording. A fragment must never authorize an action.
    # A misheard verb can still leave an exact app or pointing target.
    opening = re.match(r"(?:[帮幫]我)?[打大要展]?[开開][启啟]?", s)
    rest = s[opening.end() :].strip().lower() if opening else ""
    return bool(
        (len(s) <= 7 and (s[:2] in _ACTION_START or s.startswith(("点", "點", "按"))) and s.isalpha())
        or rest in _MAC_APPS
        or _UNCLEAR_APPS.fullmatch(rest)
        or re.fullmatch(rf"[\u3400-\u9fff]{{1,3}}[击擊]{_HERE}|[去翻][上下]一{_PAGE}", s)
        or _SHORTCUT.fullmatch(s)
        or _BUTTON.fullmatch(s)
        or _BARE_BUTTON.fullmatch(s)
        or _FIELD.fullmatch(s)
        or re.fullmatch(r"type \w+", s, re.I)
        or (re.fullmatch(r"open(?:\s+\w+){1,4}", s, re.I) and not _TASKY.search(s))
        or re.fullmatch(r"open \w+ (?:and|in) \w+", s, re.I)
        or match(s, activate=True, find_menu=True, save_menu=True, settings=True)
    )


def needs_restatement(text: str) -> bool:
    """Pause a spoken action instead of asking a planner to guess which half to execute."""
    s = _request(text).rstrip(".!。！")
    if no := _NEGATED.match(s):
        return _action_phrase(s[no.end() :])
    if _KEY_NUMBERS.fullmatch(s) or _RESTART.fullmatch(s):
        return True
    if not (edit := _REVISION.search(s)):
        return False
    if (button := _BUTTON.fullmatch(s)) and button.start(button.lastindex) == edit.start():
        # “Click the No button” names a control. A correction between two clicks does not.
        return False
    if field := _FIELD.fullmatch(s):
        literal = field[1] or field[4]
        return _quoted(literal) is None and bool(_REVISION.search(literal))
    first = s[: edit.start()].rstrip(" ,，.。!！")
    if _action_phrase(first):
        return True
    if edit[0].lower() == "no" and _TASKY.search(first):
        return False
    m = re.match(
        r"(?:(?:open|type|click|press|scroll|go)\s+(?:the )?|press(?=[0-9])|按|打[开開]|開啟|[输輸]入|[点點][击擊]?|返回|向[上下])(.+)",
        s,
        re.I,
    )
    return bool(m and _REVISION.search(m[1]) and _quoted(m[1]) is None)


_SHORT_SEARCH = re.compile(r"((?ai:search for )|搜索 ?|搜尋 ?)(.+)", re.S)
_PRIVATE_QUERY = re.compile(
    r"^aiza|cvv|cvc|ssn|passkey|authcode|authkey|onetimecode|recoveryphrase|^card$|bankcard|pin$|信用卡|[账帳帐][号號]|[银銀]行|安全[码碼]"
)


def safe_query(term) -> bool:
    """A short, user-reviewed literal. Field aliases still need the full fast_field check."""
    if not isinstance(term, str) or not re.fullmatch(r"[a-zA-Z一-鿿0-9 ]{2,40}", term):
        return False
    letters = re.sub(r"[0-9 ]", "", term).lower()
    return (
        len(letters) >= 2
        and sum(map(str.isdigit, term)) <= 3
        and term == " ".join(term.split())
        and not _PRIVATE_QUERY.search(letters)
        and not private_text(letters)
        and retainable(term)
        and not risky(term)
    )


_SEARCH_SITES = {
    "google": "www.google.com/search?q=",
    "youtube": "www.youtube.com/results?search_query=",
    "github": "github.com/search?q=",
    "wikipedia": "en.wikipedia.org/wiki/Special:Search?search=",
    "维基百科": "zh.wikipedia.org/wiki/Special:Search?search=",
}
_SITE = r"google|you ?tube|git ?hub|wikipedia"
_SITE_SEARCH = re.compile(
    rf"search\s+({_SITE})\s+for\b|(?:[帮幫]我)?[在用]\s*({_SITE}|谷歌|维基百科|維基百科)(?:\s*上)?\s*搜(?:[索寻尋]|一下)?",
    re.I | re.ASCII,
)


def site_search(text: str) -> Intent | None:
    """Reserve explicit site requests before planning. Show the literal before opening a URL."""
    s = _request(text)
    no = _NEGATED.match(s)
    if not (m := _SITE_SEARCH.match(s, no.end() if no else 0)):
        return None
    name = (m[1] or m[2]).lower().replace(" ", "")
    path = _SEARCH_SITES[{"谷歌": "google", "維基百科": "维基百科"}.get(name, name)]
    literal = s[m.end() :].strip().rstrip(".!。！")
    if no or not text.strip().isprintable():
        raise InstantError("Use one short, non-sensitive search term.")
    return site_link(path, _quoted(literal) or literal)


def site_link(path: str, term: str) -> Intent:
    """An edit can replace only the literal, never the site or the command."""
    if (
        path not in _SEARCH_SITES.values()
        or not safe_query(term)
        or _REVISION.search(" " + term)
        or _ZH_TASK.search(term)
        # Dictation can write 在 for 再. A second action is ambiguous with either spelling.
        or re.search(
            r"\b(and|then|or|but|instead|not|stop|cancel|never)\b|不要|取消|停止|[并並再][打点點播发送發]"
            r"|[点點][击擊]|打[开開]|[发發]送|播放",
            term,
            re.I,
        )
    ):
        raise InstantError("Use one short, non-sensitive search term.")
    url = "https://" + path + quote_plus(term)
    if len(url) > MAX_LINK_CHARS:
        raise InstantError("Use a shorter search term.")
    return Intent("open", text=url, site=(path, term))


def _short_search(s):
    if (match := _SHORT_SEARCH.fullmatch(s)) and (term := _quoted(match[2])) is not None:
        return match[1], term
    return None


def spoken_search(text: str, *, correction: str | None = None, short=False) -> tuple[str, str] | None:
    """Review the literal before choosing either a direct action or a planner."""
    s = _request(text).rstrip(".!。！")
    if short and (query := _short_search(s)):
        prefix, term = query
        if not safe_query(term if correction is None else correction):
            raise InstantError("Unclear search term. Type it instead.")
        if correction is None:
            return term, text
        return correction, prefix + "「" + correction + "」"
    # Recognize a damaged prefix or misplaced quote too. Only the complete
    # grammar below can authorize review. Ambiguity must not fall through.
    if not (
        (s.lower().endswith(" search button") and re.search(r"\binto (?:the )?search (?:field|box)", s, re.I))
        or (s.endswith(("按钮", "按鈕")) and re.search(r"(?:搜索|搜尋)框.*然[后後]", s))
    ):
        return None
    if (m := _FIELD.fullmatch(s)) and (m[2] or m[5]):
        literal = m[1] or m[4]
        if correction is not None:
            # Only this argument changes. named() resolves the revised request again.
            i = 1 if m[1] else 4
            literal = "「" + correction + "」"
            text = s[: m.start(i)] + literal + s[m.end(i) :]
        value = _quoted(literal)
        if value is None and literal.isalpha() and fast_name_ok(literal):
            value = literal
            # Mandarin dictation often has no quotation marks. Quote the
            # reviewed word only, without relaxing the typed grammar.
            if m[4]:
                text = s[: m.start(4)] + "「" + value + "」" + s[m.end(4) :]
        if (
            value
            and len(value) <= 40
            and value == " ".join(value.split())
            and value.isprintable()
            and retainable(value)
        ):
            return value, text
    raise InstantError("Unclear search term. Type it instead.")


_BUTTON = re.compile(r"(?:click|press) (?:the )?([\w -]{2,50}) button|" + ZH_CLICK + r"(.{2,50}?)按[钮鈕]", re.I)
# Without an explicit role, accept only common standalone Mac labels. No
# inferred keys, relative positions, confirmations or translations.
_COMMON_BUTTON = (
    r"save|save draft|save as|preview|search|refresh|next|previous|show more|show details|"
    r"保存|存储|儲存|保存草稿|另存[为為]|预览|預覽|搜索|搜尋|刷新|上一步|下一步|显示更多|顯示更多|显示详情|顯示詳細資訊"
)
_BARE_BUTTON = re.compile(rf"(?:click |press |{ZH_CLICK} *)({_COMMON_BUTTON})", re.I | re.ASCII)
_OPPOSITE = {"上一步": "下一步", "下一步": "上一步", "next": "previous", "previous": "next"}
_CONTROL = {"AXButton": "button", **dict.fromkeys(FAST_INPUT_ROLES, "field")}


def direct_button(text):
    """A missing or ambiguous common button is never a request to guess a click."""
    s = _request(text).rstrip(".!。！")
    if button := _BUTTON.fullmatch(s):
        return re.fullmatch(_COMMON_BUTTON, (button[1] or button[2]).strip(), re.I | re.ASCII)
    return _BARE_BUTTON.fullmatch(s)


def named(text, table, *, typed="", short=False) -> Intent | None:
    """Resolve both parts of a search in one pass. Only a unique, exact match can run."""
    s = _request(text).rstrip(".!。！")
    if short and (query := _short_search(s)):
        prefix, value = query
        label = "Search" if prefix.isascii() else prefix.strip()
        if table and len(text) <= 300 and text.isprintable() and safe_query(value):
            if pair := named_controls(table, label, ("field", "button"), typed):
                return Intent("element", text=value, table=table.table, controls=pair, control_label=label)
        raise InstantError("Check the search term, field and button.")
    if not table or len(text) > 300 or not text.isprintable():
        return None
    bare = False
    if field := _FIELD.fullmatch(s):
        label = field[3] or "Search"
        wanted = ("field", "button") if field[2] or field[5] else ("field",)
        value = _quoted(field[1] or field[4])
        if value is None and field[2] and field[1].isalpha() and fast_name_ok(field[1]):
            value = field[1]
        if not value or not value.strip() or not plain_line(value):
            return None
    elif button := _BUTTON.fullmatch(s):
        label = (button[1] or button[2]).strip()
        wanted, value = ("button",), ""
    elif button := _BARE_BUTTON.fullmatch(s):
        label, wanted, value, bare = button[1], ("button",), "", True
    else:
        return None
    if not fast_name_ok(label) or _TASKY.search(label) or _ZH_TASK.search(label):
        return None
    if controls := named_controls(table, label, wanted, typed, bare=bare):
        return Intent(
            "element", text=value, table=table.table, controls=controls, control_label=label, bare_button=bare
        )
    return None


def named_controls(table, label, wanted, typed, *, bare=False):
    """Recheck uniqueness before and after submission, independent of row numbering."""
    if table.truncated and (wanted != ("button",) or not table.unique_buttons):
        return None
    label = label.casefold()
    hits = {}
    for n, el in table.elements.items():
        if el.get("layer") or el.get("dialog"):
            return None
        kind = _CONTROL.get(el["role"])
        if not bare and kind not in wanted:
            continue
        if element_name(el).casefold() != label:
            if bare and el.get("label", "").casefold() == label:
                return None  # a second name on a different control
            continue
        if bare and (kind != "button" or not (el.get("title") or el.get("label"))):
            return None
        if kind in hits or (table.truncated and n not in table.unique_buttons) or not visible_control(el, table):
            return None
        if not (el.get("title") or el.get("label") or el.get("placeholder")):
            return None
        if kind == "field" and el.get("value", "") != typed:
            return None
        hits[kind] = n
    if len(hits) == len(wanted):
        return tuple(hits[k] for k in wanted)
    return None


def _typed(body: str | None) -> Intent | None:
    if body and len(body) <= MAX_TYPE_CHARS and body.isprintable():
        return Intent("type", text=body)
    return None


def _press(rest: str) -> Intent | None:
    chord = " ".join(rest.lower().replace("’", "'").split()).removeprefix("the ")
    if chord != "." and not chord.endswith((" .", "+.")):
        chord = chord.removesuffix(".").removesuffix("!")
    chord = re.sub(" keys?$", "", chord)
    # A spoken "plus" between names is a separator. At the end it is a key.
    chord = chord.replace(" +", "+").replace("+ ", "+").replace(" plus ", "+").replace(" ", "+")
    keys = parse_combo("plus" if chord == "+" else chord)
    if not keys or len(keys) > 5 or len(set(keys)) != len(keys) or any(k not in MODIFIERS for k in keys[:-1]):
        return None
    return Intent("press", keys=tuple(keys))


def match(
    text: str,
    *,
    last_scroll: tuple[float, int, int] | None = None,
    now: float | None = None,
    app: str | None = None,
    activate: bool = False,
    settings: bool = False,
    find_menu: bool = False,
    save_menu: bool = False,
) -> Intent | None:
    """The instant command `text` asks for, or None (send it to the model).

    `last_scroll` is (time, dx, dy) of the last scroll that ran in this
    session; "again" and "a little more" match only within 15 s of it.
    `app` is the app input goes to (the target app, else the frontmost app
    the client reports; None: unknown). Page navigation requires a browser.
    A Mac document window can separately offer native Find and Save commands.
    """
    if not isinstance(text, str) or "\n" in text.strip() or len(text) > MAX_TYPE_CHARS + 16:
        return None
    # Do this before stripping sentence punctuation: a final dot or ! may
    # belong to the address. Keep multi-part requests on the planner path.
    request = _request(text)
    if please := _PLEASE_SUFFIX.search(request):
        request = request[: please.start()].rstrip().removesuffix(",")
    phrase = request.rstrip("。！.!")
    if save_menu and not is_browser(app) and _SAVE.fullmatch(phrase.lower()):
        return SAVE_DOCUMENT
    if activate and (name := _switch(phrase)):
        return Intent("switch", text=name)
    if len(phrase) <= 100 and (m := _PANE.fullmatch(" ".join(phrase.lower().split()))):
        if pane := SETTINGS_PANES.get(m[m.lastindex]):
            return Intent("settings", text=pane) if settings else None
    if (m := _DIGIT_KEY.fullmatch(phrase.lower())) and (digit := _DIGITS.get(m[m.lastindex])):
        return Intent("press", keys=(digit,))
    if request and "\u3400" <= request[0] <= "\u9fff":
        if phrase.startswith(("输入", "輸入")):
            return _typed(_quoted(phrase[2:]))
        if phrase.startswith(("打开", "打開", "开启", "開啟")):
            item = phrase[2:].strip().lower()
            if name := _MAC_APPS.get(_APP_SUFFIX.sub("", item).rstrip()):
                return Intent("open", text=name)
            if _ZH_FOLDER.fullmatch(item):
                return Intent("open", text="Music folder" if item.startswith("音") else "Downloads")
            if apps := _app_list(item):
                return apps
        if m := _ZH_SCROLL.fullmatch(phrase):
            sign = 1 if m[1] == "下" else -1
            if m[2]:
                return Intent("scroll", pages=sign * (1.0 if m[2] == "一" else 0.5))
            return Intent("scroll", dy=sign * NOTCH_PX * (1 if m[3] else DEFAULT_NOTCHES))
        if m := _ZH_CLICK_HERE.fullmatch(phrase):
            return _CLICKS[m.lastgroup]
        if _ZH_FIND.fullmatch(phrase):
            request = "open the find bar"
        elif not (request := _CHINESE.get(phrase)):
            return None
    if match_open := re.fullmatch(r"open\s+(.+)", request, re.I):
        rest = match_open[1]
        quoted = _quoted(rest)
        if quoted is not None or not any(c.isspace() for c in rest):
            link = instant_link(quoted or rest)
            # A dictated sentence ends in a full stop: "Open Amazon.com."
            # Retry an unquoted bare name without one trailing period, and
            # keep the result only when it is an https link to a host with a
            # real TLD. Quoted addresses and anything with a path, query or
            # fragment keep the period, which may belong to the address.
            # App names win: "Notes." and "Safari.app." are no host, so they
            # stay app names below. The retry runs before accepting a
            # scheme-like reading ("example.org:8443." reads as a scheme).
            if (
                quoted is None
                and rest.endswith(".")
                and not any(c in rest for c in "/#?")
                and (link is None or not link.startswith("https://"))
            ):
                retry = instant_link(rest[:-1])
                if retry is not None and retry.startswith("https://"):
                    link = retry
            if link:
                return Intent("open", text=link)
    s = request.rstrip(" .!").strip()
    if not s:
        return None
    low = s.lower()
    # Split once to preserve literal text, including tabs after the verb.
    words = s.split(None, 1)
    verb, rest = words[0].lower(), words[1] if len(words) > 1 else ""
    if verb == "press":
        raw = request.split(None, 1)  # the final period can itself be the key
        return _press(raw[1]) if len(raw) == 2 else None

    # Quoted words are text to act on, never a shortcut ("search 'undo'").
    if not any(q in s for q in "\"'“”‘«»"):
        # Dictation and some keyboards send decomposed accents ("atra" plus a
        # combining acute), which the phrases below never match. Normalise
        # only this copy: the text that gets typed must stay as it was sent.
        m = _SHORTCUT.match(unicodedata.normalize("NFC", low).lstrip("¡¿").strip())
        if m and m.lastgroup:
            if "ı" in low or "ſ" in low:
                return None
            action = "find" if m.lastgroup == "find_bar" else m.lastgroup
            if action in BROWSER_ONLY and not is_browser(app):
                if find_menu and m.lastgroup == "find_bar":
                    return Intent("press", keys=("cmd", "f"), menu="find")
                # Not here, and not as anything else either: "open the find
                # bar" must not become `open "find bar"`.
                return None
            keys = ("cmd", _SHORTCUT_KEYS[action])
            tab = "new" if action == "new_tab" else None
            return Intent("press", keys=keys, browser=action in BROWSER_ONLY, tab_action=tab)

    if verb == "type" and rest:
        if (body := _quoted(rest)) is None:
            # Unquoted: literal text only when it does not read like a task
            # ("type a reply to Anna" goes to the model; quote it to type it).
            if rest[0] in _QUOTES or _ARTICLE.match(rest) or _TASKY.search(rest) or _REVISION.search(rest):
                return None
            body = rest
        return _typed(body)

    if verb == "open" and rest:
        if apps := _app_list(rest):
            return apps
        # A control name can also be an app or folder. An explicit suffix disambiguates it.
        parts = rest.lower().split()
        if parts[0] == "up":
            item = " ".join(parts[1:]).removeprefix("the ").removesuffix("?")
            if name := _MAC_APPS.get(_APP_SUFFIX.sub("", item)):
                return Intent("open", text=name)
        if parts[0] == "the" and parts[-1] in {"bar", "menu", "tab", "window", "dialog", "field", "button"}:
            return None
        raw = re.sub(r"^(the|my)\s+", "", rest, flags=re.I)
        local, app = _APP_SUFFIX.subn("", raw)
        name, folder = re.subn(r"\sfolder$", "", local.rstrip(), flags=re.I)
        name = name.rstrip()
        if name == raw and re.match(r"find\b", name, re.I) and not name.lower().endswith(".app"):
            if name.lower().split() != ["find", "my"]:
                return None
        if (
            not name
            or len(name) > MAX_OPEN_CHARS
            or len(name.split()) > 4
            or not _OPEN_NAME.match(name)
            or _ARTICLE.match(name)
            or _TASKY.search(name)
            or _REVISION.search(name)
            or _RESTART.fullmatch(s)
            or re.search(r"\band\d", name, re.I)
            or (_UNCLEAR_APPS.fullmatch(" ".join(name.lower().split())) and not is_browser(name))
            or name.lower() in {"tab", "window", "it", "this", "that", "up", "a new tab", "new tab"}
        ):
            return None
        key = name.lower()
        if not app and not folder:
            title = " ".join(key.split())
            if title in SETTINGS_PANES or title.endswith(" settings") and title != "system settings":
                return None
        if folder:
            return Intent("open", text=name if open_kind(name) == "folder" else name + " folder")
        if app and key in FOLDERS:
            return Intent("open", text=name + ".app")
        return Intent("open", text=_MAC_APPS.get(key, name))

    if m := _SCROLL.match(low):
        sign = 1 if m[1] == "down" else -1
        notches = int(m[2]) if m[2] else DEFAULT_NOTCHES
        if m[3] and m[3] != "more":
            notches = 8 if "lot" in m[3] else 1
        if 1 <= notches <= MAX_NOTCHES:
            return Intent("scroll", dy=sign * notches * NOTCH_PX)
        return None

    if m := _PAGE_SCROLL.match(low):
        sign = 1 if m[1] == "down" else -1
        if m[2]:
            return Intent("scroll", pages=sign * 0.5)
        n = 1 if m[3] == "a" else int(_DIGITS.get(m[3], m[3]))
        return Intent("scroll", pages=float(sign * n)) if 1 <= n <= MAX_PAGES else None
    if m := _PAGE_KEY.match(low):
        return Intent("scroll", pages=1.0 if m[1] == "down" else -1.0)
    if m := _TAB.match(low):
        if m[1] == "next":
            return Intent("press", keys=("control", "tab"), tab_action="next")
        return Intent("press", keys=("control", "shift", "tab"), tab_action="previous")
    if m := _ZOOM.match(low):
        return Intent("press", keys=("cmd", "=" if m[1] == "in" else "-"))
    if m := _CLICK.match(low):
        return _CLICKS[m[1]]

    m, another = _REPEAT.match(low), _ANOTHER_PAGE.match(low)
    if (m or another) and last_scroll is not None and now is not None:
        t, dx, dy = last_scroll
        if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
            return Intent("repeat", dx=dx, dy=dy, scale=0.5 if m and m.group(2) else 1.0)
    if another and low.endswith(("page", "screen")):
        return Intent("scroll", pages=1.0)
    return None


def _scaled(v: int, k: float) -> int:
    """`v` times `k`, at least one 40 px line, same direction."""
    if not v:
        return 0
    return int(math.copysign(max(40, round(abs(v) * k)), v))


def plan(intent: Intent, width: int, height: int, pointer: tuple[int, int] | None = None) -> list[str]:
    """Command lines for `intent` on a frame of `width` x `height` pixels.

    `pointer` is the user's pointer in that frame's pixels, or None when it
    is unknown or outside the frame. Scrolls land at the pointer when known
    (the pointer then does not jump), else at the frame centre. A click
    needs the pointer.
    """
    if width <= 0 or height <= 0:
        raise InstantError("no screen frame yet")
    if pointer is not None and not (0 <= pointer[0] < width and 0 <= pointer[1] < height):
        pointer = None
    x, y = pointer if pointer is not None else (width // 2, height // 2)
    k = intent.kind
    if k == "scroll":
        dy = intent.dy
        if intent.pages:
            dy = int(math.copysign(max(NOTCH_PX, round(abs(intent.pages) * height * PAGE_FRACTION)), intent.pages))
        return [f"scroll {x} {y} {intent.dx} {dy}"]
    if k == "repeat":
        return [f"scroll {x} {y} {_scaled(intent.dx, intent.scale)} {_scaled(intent.dy, intent.scale)}"]
    if k == "element":
        if not intent.controls:
            raise InstantError("Search controls changed. Check the app before trying again.")
        n = intent.controls[0]
        return [f"type #{n} {quote(intent.text)}" if intent.text else f"press #{n}"]
    if k == "press":
        return ["press " + format_combo(intent.keys)]
    if k == "type":
        return ["type " + quote(intent.text)]
    if k in ("open", "switch", "settings"):
        if error := link_error(intent.text):
            raise InstantError(error)
        if len(intent.text) > MAX_LINK_CHARS:
            raise InstantError(f"open address exceeds {MAX_LINK_CHARS} characters")
        return ["open " + quote(app) for app in (intent.text, *intent.also)]
    if k == "click":
        if pointer is None:
            raise InstantError(
                "Point at what to click, then hold the talk keys and say “click”: "
                "the pointer is not over the screen Let it Cook sees."
            )
        if intent.count == 2:
            return [f"double {x} {y}"]
        return [f"click {x} {y}" + (" right" if intent.button == "right" else "")]
    raise InstantError(f"unknown instant command {k!r}")


def pointer_in_frame(gx: float, gy: float, frame, displays: dict) -> tuple[int, int] | None:
    """Use the app crop if supplied. Never fall back from a bad crop to the whole display."""
    try:
        if "region" in frame.meta:
            bounds = frame.meta["region"]
        else:
            d = displays[frame.meta["display"]]
            ox, oy = d["origin"]
            bounds = [ox, oy, d["width_pt"], d["height_pt"]]
        if isinstance(bounds, list) and len(bounds) == 4 and coordinates(gx, gy, *bounds):
            return Mapping(frame.width, frame.height, *bounds).to_shot(gx, gy)
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return None
