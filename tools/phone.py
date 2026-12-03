"""Send files and screenshots from the PC to the user's phone through the Telegram bot ("send me my resume",
"send me a screenshot of my left screen")."""
import io
import os

from tools import files

MAX_BYTES = 50 * 1024 * 1024  # Telegram's limit for bots


def _bot():
    import telegram_bot

    return telegram_bot.active


def send_to_phone(path: str, caption: str = "") -> str:
    """Send a file to the phone (Telegram), and offer it for download in the dashboard's feed too."""
    from dashboard import server

    real = files.resolve(path)
    if not os.path.isfile(real):
        return f"No file at {real}." + (" That's a folder; pick a file in it." if os.path.isdir(real) else "")
    size, name = os.path.getsize(real), os.path.basename(real)
    places = []
    if server._server is not None and server.share_file(real, f"📎 {caption or name}"):
        places.append("the dashboard")
    bot = _bot()
    if bot is not None and bot.chat_id is not None:
        if size > MAX_BYTES:
            return (f"{name} is {size // 2**20} MB; Telegram only lets bots send files up to 50 MB"
                    + (", so it's only on the dashboard." if places else "."))
        bot.send_file(real, caption)
        places.append("your phone")
    if not places:
        return "Neither Telegram nor the dashboard is on, so there's nowhere to send the file."
    return f"Sent {name} ({max(1, size // 1024)} KB) to {' and '.join(places)}."


ALL_SCREENS = ("", "all", "both", "every", "everything", "all screens", "all monitors", "all of them", "whole",
               "screen", "screens", "monitor", "monitors", "pc", "computer", "desktop")
MAX_PHOTO_SIDE = 4096  # Telegram photos: width + height must stay under 10000


def _window_shot(name: str):
    """(image, "Spotify window") of an app window, brought to the front first so nothing covers it; or (None, why)."""
    import time

    import win32con
    import win32gui
    from PIL import ImageGrab

    from tools import system

    found = system._matching_windows(name)
    if not found:
        window = _browser_tab(name)  # a browser tab that isn't the one showing
        if window is None:
            return None, f"No open window or browser tab like '{name}'."
        found = [window]
    window = found[0]
    hwnd = window["hwnd"]
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    system.focus_window(window["title"])
    time.sleep(0.4)  # let it draw
    try:  # the window itself, without the invisible border Windows adds around it
        import ctypes
        from ctypes import wintypes

        rect = wintypes.RECT()
        ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect))
        box = (rect.left, rect.top, rect.right, rect.bottom)
        if box[2] - box[0] < 50:
            raise OSError
    except Exception:
        box = win32gui.GetWindowRect(hwnd)
    return ImageGrab.grab(bbox=box, all_screens=True), f"{system._app_label(window)} window"


BROWSERS = ("chrome", "msedge", "brave", "firefox", "opera")
MAX_TABS = 40


def _browser_tab(name: str) -> dict | None:
    """Switch a browser window to the tab whose title has `name` in it (Ctrl+Tab through its tabs) and return that
    window, or None. A browser window's title is only the tab that's showing, so other tabs have to be looked at."""
    import time

    import win32gui

    from tools import system

    wanted = name.lower().strip()
    if len(wanted) < 3:
        return None
    for window in [w for w in system._app_windows() if w["exe"] in BROWSERS]:
        hwnd = window["hwnd"]
        system.focus_window(window["title"])
        time.sleep(0.3)
        first = win32gui.GetWindowText(hwnd)
        for _ in range(MAX_TABS):
            system._press_combo(0x11, 0x09)  # Ctrl+Tab: the next tab
            time.sleep(0.25)
            title = win32gui.GetWindowText(hwnd)
            if wanted in title.lower():
                return {**window, "title": title}
            if title == first:
                break  # round once: not in this window
    return None


def capture(target: str = "", window: str = "") -> tuple[bytes | None, str]:
    """(JPEG, what) of all screens, one monitor ("left", "main") or an app window ("Spotify", "Chrome").
    A name that isn't a monitor is tried as a window. (None, why) when it can't."""
    from PIL import ImageGrab

    from tools import monitors

    # "my left screen" -> "left"; "my screen" -> "" (all of them)
    words = [w for w in target.lower().split() if w not in ("my", "the", "screen", "screens", "monitor", "monitors")]
    wanted = " ".join(words)
    if window.strip():
        image, what = _window_shot(window.strip())
    elif wanted in ALL_SCREENS or len(monitors.monitors()) == 1 and not wanted:
        image, what = ImageGrab.grab(all_screens=True), "screens" if len(monitors.monitors()) > 1 else "screen"
    elif monitors.find_monitor(wanted):
        target_monitor = monitors.find_monitor(wanted)
        image, what = ImageGrab.grab(bbox=tuple(target_monitor["rect"]), all_screens=True), f"{wanted} screen"
    else:
        image, what = _window_shot(target.strip())
        if image is None:
            return None, f"No monitor or open window called '{target}'. Monitors:\n{monitors.list_monitors()}"
    if image is None:
        return None, what
    image = image.convert("RGB")
    image.thumbnail((MAX_PHOTO_SIDE, MAX_PHOTO_SIDE))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=85)
    return buffer.getvalue(), what


def send_screenshot(monitor: str = "", caption: str = "", window: str = "") -> str:
    """Take a screenshot and send it to the phone and the dashboard: no file, nothing to confirm (it's the user's own
    phone and dashboard)."""
    jpeg, what = capture(monitor, window)
    if jpeg is None:
        return what
    caption = caption or f"Your {what} right now."
    places = []
    from dashboard import server

    if server._server is not None:
        server.share_screenshot(jpeg, f"📸 {caption}")
        places.append("the dashboard")
    bot = _bot()
    if bot is not None and bot.chat_id is not None:
        try:
            bot.api.send_photo(bot.chat_id, jpeg, caption)
            places.append("your phone")
        except Exception as e:
            return f"Couldn't send the screenshot to your phone: {e}" + (" (it's on the dashboard)" if places else "")
    if not places:
        return "Neither Telegram nor the dashboard is on, so there's nowhere to send the screenshot."
    return f"Sent a screenshot of your {what} to {' and '.join(places)}."


def confirmation(name: str, inputs: dict) -> str | None:
    if name != "send_to_phone":
        return None
    real = files.resolve(inputs.get("path", ""))
    if files.is_sensitive(real):
        return f"Send {os.path.basename(real)} to your phone? It may contain passwords or keys."
    if not files.is_allowed(real):
        return f"Send {real} to your phone? It's outside your usual folders."
    return None


TOOLS = [{
    "name": "send_screenshot",
    "description": "Take a screenshot and send it to the user's phone (Telegram) and the dashboard, in one step: "
                   "use this whenever they want a screenshot or picture of their screen. It can be all screens, one "
                   "monitor, or one app's window. Don't ask which screen and don't save a file first: if they didn't "
                   "name a monitor or window, leave both empty and all screens are sent.",
    "input_schema": {
        "type": "object",
        "properties": {"monitor": {"type": "string", "description": "e.g. 'left', 'right', 'main'; empty = all"},
                       "window": {"type": "string", "description": "An app window or a browser tab instead of a "
                                  "screen, e.g. 'Spotify', 'TradingView', or a tab's name like 'YouTube' or 'Gmail' "
                                  "(it's brought to the front first)"},
                       "caption": {"type": "string"}},
        "required": []
    }
}, {
    "name": "send_to_phone",
    "description": "Send a file from the PC to the user's phone via Telegram (e.g. 'send me my resume'). Use "
                   "find_files first if you don't know the exact path. Files the user sends from the phone are "
                   "saved in Downloads\\From phone.",
    "input_schema": {
        "type": "object",
        "properties": {"path": {"type": "string"}, "caption": {"type": "string"}},
        "required": ["path"]
    }
}]

TOOL_MAP = {"send_to_phone": send_to_phone, "send_screenshot": send_screenshot}
