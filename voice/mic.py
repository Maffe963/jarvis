"""One microphone stream shared by the wake word and speech recording.

Keeping a single stream open means nothing said right after "hey Jarvis" is lost while a new
stream starts up.
"""
import json
import os
import queue
import threading

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000
BLOCK = 1280  # 80 ms, what openWakeWord expects

_blocks: queue.Queue = queue.Queue()
_stream = None
muted = threading.Event()  # while set, Jarvis hears only silence
level = 0.0  # loudness (peak) of the latest 80 ms, for the orb's voice bars
STATE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "memory", "mic.json")
on_change: list = []  # called after set_listening (the tray icon redraws)


def set_listening(on: bool) -> None:
    """Voice activation on or off. Off: the mic hears only silence, so "hey Jarvis" does nothing, until it's turned
    back on (tray, Telegram /voice on, or the dashboard). Remembered across restarts."""
    (muted.clear if on else muted.set)()
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"listening": on}, f)
    except OSError:
        pass
    for callback in on_change:
        try:
            callback()
        except Exception:
            pass


def listening() -> bool:
    return not muted.is_set()


try:
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        if json.load(f).get("listening") is False:
            muted.set()
except (OSError, ValueError, AttributeError):
    pass


def _on_audio(indata, frames, time_info, status) -> None:
    global level
    block = indata[:, 0].copy()
    if muted.is_set():
        block[:] = 0
    level = float(np.abs(block).max()) if len(block) else 0.0
    _blocks.put(block)


def read(timeout: float | None = None) -> np.ndarray | None:
    """Next 80 ms of float32 mono audio, opening the mic on first use. None if `timeout` passes first."""
    global _stream
    if _stream is None:
        _stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                                 blocksize=BLOCK, callback=_on_audio)
        _stream.start()
    try:
        return _blocks.get(timeout=timeout)
    except queue.Empty:
        return None


def flush() -> None:
    """Drop buffered audio, e.g. Jarvis's own voice picked up while it was speaking."""
    while True:
        try:
            _blocks.get_nowait()
        except queue.Empty:
            return
