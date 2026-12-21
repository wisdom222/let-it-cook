"""App names shared by voice shortcuts and foreground verification."""

import unicodedata

# macOS display names, including traditional names transcribed in simplified script.
# Skip ambiguous readings such as 计算机 (computer).
MAC_APPS = {
    alias.lower(): names[0]
    for names in (
        ("Safari",),
        ("Xcode", "X Code"),
        ("Firefox", "Fire Fox"),
        ("Google Chrome", "Chrome"),
        ("Finder", "访达", "訪達"),
        ("Notes", "备忘录", "備忘錄"),
        ("Calendar", "日历", "日曆", "行事曆", "行事历"),
        ("Calculator", "计算器", "計算器", "計算機"),
        ("Mail", "邮件", "郵件"),
        ("TextEdit", "Text Edit", "文本编辑", "文字編輯", "文字编辑"),
        ("System Settings", "系统设置", "系統設置", "系統設定", "系统设定"),
        ("Reminders", "提醒事项", "提醒事項"),
        ("Preview", "预览", "預覽", "預覽程式", "预览程式"),
        ("Messages", "信息", "訊息", "讯息"),
        ("Photos", "照片", "相片"),
    )
    for alias in names
}

# The only bare folder names resolved by the Mac (OpenTarget.folders).
_FOLDERS = frozenset(
    "home|home folder|desktop|documents|downloads|pictures|music|movies|public|applications|~".split("|")
)


def _name(text: str) -> str:
    return unicodedata.normalize("NFC", text.strip().lower()).removesuffix(".app").rstrip()


def same_app(opened: str, front: str, *, reported: bool = False) -> bool:
    """Use the Mac's display name when available. Only a request can be a folder or alias."""
    a, b = _name(opened), _name(front)
    if reported:
        return bool(a and a == b)
    current = MAC_APPS.get(b, b)
    request = opened.strip().lower()
    if request in _FOLDERS or request.startswith(("/", "~/")):
        return current == "Finder"
    return bool(a and MAC_APPS.get(a, a) == current)
