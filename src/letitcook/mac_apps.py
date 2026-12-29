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
        ("Music", "Apple Music", "音乐", "音樂"),
    )
    for alias in names
}

# Voice aliases map to names only. The Mac chooses the System Settings extension.
SETTINGS_PANES = {
    alias.lower(): names[0] + " Settings"
    for names in (
        ("Accessibility", "辅助功能", "輔助功能", "辅助使用", "輔助使用"),
        ("Appearance", "外观", "外觀"),
        ("Bluetooth", "蓝牙", "藍牙"),
        ("Displays", "display", "显示器", "顯示器"),
        ("Keyboard", "键盘", "鍵盤"),
        ("Mouse", "鼠标", "滑鼠"),
        ("Notifications", "notification", "通知"),
        (
            "Privacy & Security",
            "privacy and security",
            "privacy",
            "隐私与安全性",
            "隐私与安全",
            "隐私权与安全性",
            "隱私權與安全性",
            "私隐与保安",
            "私隱與保安",
        ),
        ("Sound", "声音", "聲音"),
        ("Trackpad", "track pad", "touchpad", "触控板", "觸控板", "触控式轨迹板", "觸控式軌跡板"),
        ("Wallpaper", "墙纸", "壁纸", "背景图片", "背景圖片", "桌布"),
        ("Wi-Fi", "wifi", "wi fi", "wi‑fi", "无线局域网", "无线区域网络", "無線區域網路"),
    )
    for alias in names
}

# Music is the player unless the user explicitly asks for the folder.
FOLDERS = frozenset("home desktop documents downloads pictures movies public applications".split())


def open_kind(text: str) -> str:
    """The workspace receipt required for a validated open command."""
    name = text.strip().lower()
    if name.startswith(("http:", "https:")):
        return "url"
    if name.startswith("mailto:"):
        return "draft"
    if name.startswith(("/", "~/")) or name == "~" or name.endswith(" folder") or name in FOLDERS:
        return "folder"
    return "app"


def _name(text: str) -> str:
    return unicodedata.normalize("NFC", text.strip().lower()).removesuffix(".app").rstrip()


def same_app(opened: str, front: str, *, reported: bool = False) -> bool:
    """Use the Mac's display name when available. Only a request can be a folder or alias."""
    a, b = _name(opened), _name(front)
    if reported:
        return bool(a and a == b)
    current = MAC_APPS.get(b, b)
    if open_kind(opened) == "folder":
        return current == "Finder"
    if opened.rstrip().lower().endswith((" app", " application")):
        a = a.rsplit(" ", 1)[0].rstrip()
    return bool(a and MAC_APPS.get(a, a) == current)
