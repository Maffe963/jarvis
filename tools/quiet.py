"""No console windows popping up (Windows).

Jarvis runs without a window (pythonw), but every console program it starts (Claude Code, which is a .cmd file, git,
pip, PowerShell, ffmpeg, Tailscale...) gets a console window of its own unless it's asked not to. install() makes that
the default for the ones Jarvis runs in the background: anything whose input or output Jarvis reads (piped) or
throws away, started without creationflags of its own. Programs started for you to see (apps, File Explorer) aren't
piped, so they open as usual.
"""
import os
import subprocess

CREATE_NO_WINDOW = 0x08000000


def background(kwargs: dict) -> bool:
    """Whether a Popen with these keyword arguments is a background helper that should get no window."""
    if kwargs.get("creationflags"):
        return False  # it chose its own (e.g. a detached process)
    return any(kwargs.get(k) is not None for k in ("stdin", "stdout", "stderr"))


def install() -> None:
    if os.name != "nt" or getattr(subprocess.Popen, "_jarvis_quiet", False):
        return
    original = subprocess.Popen.__init__

    def init(self, *args, **kwargs):
        if background(kwargs):
            kwargs["creationflags"] = CREATE_NO_WINDOW
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = init
    subprocess.Popen._jarvis_quiet = True
