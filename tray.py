"""Run Jarvis in the background with an icon by the clock (this is what the Jarvis shortcut starts).

    .venv/Scripts/pythonw.exe keepalive.py --tray   (restarts it after a crash; or main.py --tray directly)

Output goes to memory/jarvis.log instead of a console window. Starting Jarvis while it's already running
turns the running one off, so the shortcut works as an on/off switch.
"""
import ctypes
import os
import sys
import threading
import traceback

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(ROOT, "memory", "jarvis.log")
MAX_LOG_BYTES = 1_000_000
OFF_SWITCH = "Local\\JarvisTurnOff"
CRASH_FILE = os.path.join(ROOT, "memory", "crash.log")

_mutex = None
_icon = None
_crash_log = None  # kept open: faulthandler writes to it at the moment of a crash


def claim_single_instance() -> bool:
    """False if another Jarvis is already listening (two would both answer)."""
    global _mutex
    kernel32 = ctypes.windll.kernel32
    _mutex = kernel32.CreateMutexW(None, False, "Local\\JarvisVoiceAssistant")
    return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def turn_off_running_jarvis() -> None:
    """Ask the Jarvis that's already running to shut down (it says 'Jarvis offline' and exits)."""
    import win32event

    win32event.SetEvent(win32event.CreateEvent(None, False, False, OFF_SWITCH))


def listen_for_off_switch() -> None:
    """Shut down when another start of Jarvis asks this one to turn off."""
    import win32event

    event = win32event.CreateEvent(None, False, False, OFF_SWITCH)

    def wait():
        win32event.WaitForSingleObject(event, win32event.INFINITE)
        turn_off()

    threading.Thread(target=wait, daemon=True).start()


def turn_off() -> None:
    from voice import tts

    print("[turned off]")
    tts.stop()
    try:
        tts.speak("Jarvis offline.")
    except Exception:
        pass
    if _icon is not None:
        _icon.stop()
    _shutdown()


def _icon_image(muted: bool):
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((2, 2, 62, 62), fill=(110, 110, 110) if muted else (37, 120, 230))
    draw.text((32, 33), "J", fill="white", anchor="mm", font=ImageFont.load_default(size=40))
    if muted:
        draw.line((12, 12, 52, 52), fill="white", width=6)
    return img


def _state() -> str:
    """What Jarvis is doing right now, for the orb."""
    from voice import mic, stt, tts

    main = sys.modules.get("__main__")  # main.py runs as the program itself, so use that copy, not a new import
    if mic.muted.is_set():
        return "muted"
    if tts.speaking.is_set():
        return "speaking"
    if stt.listening.is_set():
        return "listening"
    if hasattr(main, "busy") and main.busy():
        return "thinking"
    return "idle"


def _redirect_output() -> None:
    if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > MAX_LOG_BYTES:
        os.replace(LOG_FILE, LOG_FILE + ".old")
    log = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log
    # A native crash leaves no Python traceback; faulthandler writes what every thread was doing to crash.log.
    import faulthandler

    if os.path.exists(CRASH_FILE) and os.path.getsize(CRASH_FILE) > MAX_LOG_BYTES:
        os.replace(CRASH_FILE, CRASH_FILE + ".old")
    global _crash_log
    _crash_log = open(CRASH_FILE, "a", encoding="utf-8")
    faulthandler.enable(_crash_log, all_threads=True)


def _shutdown(code: int = 0) -> None:
    import brain

    if brain._session is not None:
        brain._session.close()
    os._exit(code)  # the voice loop and its threads can't be interrupted politely


def _open_dashboard() -> None:
    import webbrowser

    from dashboard import server

    if server.url():
        webbrowser.open(server.url())


def run(run_voice) -> None:
    global _icon
    if not claim_single_instance():
        if os.environ.get("JARVIS_RESTARTED"):
            return  # keepalive restarting after a crash, but Jarvis was started again meanwhile: leave that one on
        turn_off_running_jarvis()  # the shortcut is an on/off switch
        return
    _redirect_output()
    listen_for_off_switch()

    import pystray
    import brain

    from voice import mic

    def provider_item(name, provider):
        def choose(icon, item):
            brain.switch_conversation(provider)
            icon.update_menu()
        return pystray.MenuItem(name, choose, radio=True,
                                checked=lambda item: brain.conversation_provider() == provider,
                                visible=lambda item: brain.BACKEND == "hybrid")

    def redraw():
        icon.icon = _icon_image(mic.muted.is_set())
        icon.title = "Jarvis (voice off)" if mic.muted.is_set() else "Jarvis"

    icon = pystray.Icon("jarvis", _icon_image(mic.muted.is_set()),
                        "Jarvis (voice off)" if mic.muted.is_set() else "Jarvis", pystray.Menu(
        pystray.MenuItem("Voice activation", lambda icon, item: mic.set_listening(mic.muted.is_set()),
                         checked=lambda item: not mic.muted.is_set()),
        provider_item("Use Codex", "codex"),
        provider_item("Use Claude Code", "claude"),
        pystray.MenuItem("Open dashboard", lambda icon, item: _open_dashboard()),
        pystray.MenuItem("Open log", lambda icon, item: os.startfile(LOG_FILE)),
        pystray.MenuItem("Turn Jarvis off", lambda icon, item: turn_off()),
    ))
    _icon = icon
    mic.on_change.append(redraw)  # also when it's switched from Telegram or the dashboard
    icon.run_detached()
    import orb  # the floating ring in the corner (JARVIS_ORB=off hides it)

    orb.start(_state)
    crashed = False
    try:
        run_voice()
    except Exception:
        traceback.print_exc()
        crashed = True
    finally:
        icon.stop()
        _shutdown(1 if crashed else 0)  # 1: keepalive starts it again
