"""The orb: a floating HUD ring in a corner of the screen that comes alive with Jarvis (from Oli's Jarvis).

Hidden while Jarvis waits for "hey Jarvis". When woken it grows into the ring; voice bars around it follow your
voice while you talk and Jarvis's voice while he answers; the ring spins while he thinks; then it shrinks away.
It never takes a click or focus (clicks go straight through to whatever is underneath).

Settings (.env): JARVIS_ORB=off hides it, JARVIS_ORB_SIZE (ring size, default 220), JARVIS_ORB_CORNER
(bottom-right, bottom-left, top-right, top-left or centre). tray.py starts it in its own thread.
Try it on its own: .venv\\Scripts\\python.exe orb.py --demo
"""
import ctypes
import math
import os
import random
import sys
import threading
import time

KEY = "#010203"  # the window's background colour, made fully transparent
FPS = 30
BARS = 64
DISC = (8, 16, 30)
COLOURS = {  # (glow, core): same family as icon_art.py
    "listening": ((64, 255, 214), (215, 255, 245)),
    "thinking": ((64, 214, 255), (200, 245, 255)),
    "speaking": ((110, 185, 255), (230, 238, 255)),
    "idle": ((64, 214, 255), (200, 245, 255)),
    "muted": ((120, 128, 140), (170, 175, 185)),
}
TARGET_SIZE = {"listening": 1.0, "speaking": 1.0, "thinking": 0.9}  # anything else shrinks away


def _hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(v))) for v in rgb)


def _mix(a, b, t: float):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


class Orb:
    def __init__(self, get_state, get_levels):
        import tkinter as tk

        self.get_state, self.get_levels = get_state, get_levels
        self.root = root = tk.Tk()
        root.withdraw()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=KEY)
        root.attributes("-transparentcolor", KEY)

        dpi = 96
        try:
            dpi = ctypes.windll.user32.GetDpiForSystem()
        except Exception:
            pass
        self.ring = int(int(os.environ.get("JARVIS_ORB_SIZE", "220") or 220) * dpi / 96)
        self.win = int(self.ring * 1.55)  # room for the voice bars around the ring
        self.canvas = tk.Canvas(root, width=self.win, height=self.win, bg=KEY, highlightthickness=0, bd=0)
        self.canvas.pack()
        root.geometry(f"{self.win}x{self.win}+{self._x()}+{self._y()}")
        root.update_idletasks()
        self._make_click_through()

        self.scale = 0.0
        self.spin = 0.0
        self.level = 0.0
        self.amps = [0.0] * (BARS // 2)
        self.shown = False
        self.state = "idle"

    # --- placement --------------------------------------------------------------------------------------------
    def _work_area(self):
        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
        r = RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0):  # SPI_GETWORKAREA
            return r.left, r.top, r.right, r.bottom
        return 0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight()

    def _corner(self) -> str:
        return (os.environ.get("JARVIS_ORB_CORNER", "bottom-right") or "bottom-right").lower().replace("center", "centre")

    def _x(self) -> int:
        left, _, right, _ = self._work_area()
        corner, margin = self._corner(), -int(self.win * 0.12)  # the bars' empty edge can overlap the screen edge
        if corner == "centre":
            return (left + right - self.win) // 2
        return left - margin if "left" in corner else right - self.win + margin

    def _y(self) -> int:
        _, top, _, bottom = self._work_area()
        corner, margin = self._corner(), -int(self.win * 0.12)
        if corner == "centre":
            return (top + bottom - self.win) // 2
        return top - margin if "top" in corner else bottom - self.win + margin

    def _make_click_through(self) -> None:
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetAncestor(self.root.winfo_id(), 2)  # GA_ROOT: the real top-level window
            style = user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
            # layered + transparent (clicks pass through) + tool window (no taskbar button) + never activates
            user32.SetWindowLongW(hwnd, -20, style | 0x80000 | 0x20 | 0x80 | 0x08000000)
        except Exception as e:
            print(f"[orb] couldn't make it click-through ({e})")

    # --- animation --------------------------------------------------------------------------------------------
    def tick(self) -> None:
        try:
            self.step()
            self.draw()
        except Exception as e:  # a drawing hiccup must never take Jarvis down
            print(f"[orb] {e}")
        self.root.after(int(1000 / FPS), self.tick)

    def step(self) -> None:
        state = self.get_state()
        self.state = state if state in TARGET_SIZE else self.state  # keep the last look while shrinking
        target = TARGET_SIZE.get(state, 0.0)
        self.scale += (target - self.scale) * (0.22 if target > self.scale else 0.14)
        mic_level, voice_level = self.get_levels()
        if state == "listening":
            raw = min(1.0, (mic_level / 0.12) ** 0.7)
        elif state == "speaking":
            raw = min(1.0, voice_level / 0.3)
        elif state == "thinking":
            raw = 0.12 + 0.06 * math.sin(time.time() * 3)
        else:
            raw = 0.0
        self.level += (raw - self.level) * (0.5 if raw > self.level else 0.2)
        self.spin = (self.spin + (6.0 if state == "thinking" else 0.6)) % 360
        for i in range(len(self.amps)):  # each bar wobbles around the overall level
            want = self.level * (0.35 + 0.65 * random.random()) * (1 - 0.35 * abs(math.sin(i * 0.37)))
            self.amps[i] += (want - self.amps[i]) * 0.45

        visible = self.scale > 0.03
        if visible and not self.shown:
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self.shown = True
        elif not visible and self.shown:
            self.root.withdraw()
            self.shown = False

    def draw(self) -> None:
        cv = self.canvas
        cv.delete("all")
        if not self.shown:
            return
        c = self.win / 2
        R = self.ring / 2 * self.scale
        glow, core = COLOURS.get(self.state, COLOURS["idle"])
        dim = _mix(DISC, glow, 0.45)
        oval = lambda r, **kw: cv.create_oval(c - r, c - r, c + r, c + r, **kw)  # noqa: E731

        # voice bars, mirrored left/right, outside the ring
        width = max(2, int(R * 0.045))
        for i in range(BARS):
            amp = self.amps[i if i < BARS // 2 else BARS - 1 - i]
            a = math.radians(i * 360 / BARS - 90)
            r1, r2 = R * 1.06, R * (1.08 + 0.34 * amp)
            cv.create_line(c + r1 * math.cos(a), c + r1 * math.sin(a), c + r2 * math.cos(a), c + r2 * math.sin(a),
                           fill=_hex(_mix(dim, glow, 0.4 + 0.6 * amp)), width=width, capstyle="round")
        # halo, then the dark disc
        for k in range(5):
            oval(R * (1.04 - k * 0.008), fill=_hex(_mix(DISC, glow, 0.08 + k * 0.05)), outline="")
        oval(R, fill=_hex(DISC), outline=_hex(_mix(DISC, glow, 0.55)), width=max(1, int(R * 0.02)))
        # ticks
        if R > 45:
            for i in range(48):
                a = math.radians(i * 7.5 + self.spin * 0.25)
                long = i % 4 == 0
                r1, r2 = R * (0.83 if long else 0.86), R * 0.93
                cv.create_line(c + r1 * math.cos(a), c + r1 * math.sin(a), c + r2 * math.cos(a),
                               c + r2 * math.sin(a), fill=_hex(glow if long else dim), width=max(1, int(R * 0.015)))
        # segmented ring (spins)
        rr = R * 0.68
        for i in range(10):
            cv.create_arc(c - rr, c - rr, c + rr, c + rr, start=self.spin + i * 36, extent=23, style="arc",
                          outline=_hex(glow), width=max(2, int(R * 0.085)))
        oval(R * 0.5, outline=_hex(dim), width=max(1, int(R * 0.018)))
        # core: a soft glow that swells with the voice, and the bright centre
        swell = 0.9 + 0.35 * self.level
        for k in range(8):
            oval(R * (0.42 - k * 0.026) * swell, fill=_hex(_mix(DISC, glow, 0.12 + k * 0.11)), outline="")
        oval(R * 0.19 * swell, fill=_hex(core), outline="")

    def run(self) -> None:
        self.tick()
        self.root.mainloop()


def start(get_state) -> None:
    """Start the orb in its own thread (Tk must stay in the thread that made it). No-op if JARVIS_ORB=off."""
    if (os.environ.get("JARVIS_ORB", "on") or "on").lower() in ("off", "0", "false", "no"):
        return

    def levels():
        from voice import mic, tts

        now = time.monotonic()
        return mic.level, tts.playback_level(now - 0.06, now, "max")

    def run():
        try:
            ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # crisp on scaled screens
        except Exception:
            pass
        try:
            Orb(get_state, levels).run()
        except Exception as e:
            print(f"[orb] not shown: {e}")

    threading.Thread(target=run, daemon=True, name="orb").start()


if __name__ == "__main__" and "--demo" in sys.argv:
    # Cycles listening -> thinking -> speaking -> gone, with fake sound, so you can see it without Jarvis.
    t0 = time.time()

    def demo_state():
        t = (time.time() - t0) % 12
        return "listening" if t < 3.5 else "thinking" if t < 6 else "speaking" if t < 10 else "idle"

    def demo_levels():
        t = time.time()
        v = abs(math.sin(t * 7)) * (0.5 + 0.5 * abs(math.sin(t * 1.3)))
        return 0.1 * v, 0.3 * v

    try:
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass
    orb = Orb(demo_state, demo_levels)
    orb.root.after(int(float(sys.argv[sys.argv.index("--demo") + 1]) * 1000) if len(sys.argv) > 2 else 24000,
                   orb.root.destroy)
    orb.run()
