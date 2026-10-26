import gc
import os
import threading
from collections import deque

import numpy as np
from faster_whisper import WhisperModel

from voice import mic, tts, turn
from voice.mic import BLOCK, SAMPLE_RATE

SPEECH_START_BLOCKS = 3  # 240 ms of sound before it counts as speech
PRE_ROLL_BLOCKS = 6      # keep 480 ms from before speech was detected
EARLY_SILENCE_S = 0.4    # after this much quiet, start transcribing in case they've finished (see Early)

_model = None
_model_lock = threading.Lock()  # loaded in the background when waking from standby


CPU_MODELS = ("tiny.en", "base.en", "small.en", "tiny", "base", "small")  # bigger ones are too slow on the CPU


def _cuda_ready() -> bool:
    """Let CTranslate2 find NVIDIA's cuBLAS/cuDNN DLLs (the nvidia-* pip packages in the venv), if there's a GPU."""
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() < 1:
            return False
        import nvidia

        for base in nvidia.__path__:
            for name in os.listdir(base):
                folder = os.path.join(base, name, "bin")
                if os.path.isdir(folder):
                    os.add_dll_directory(folder)
                    if folder not in os.environ.get("PATH", ""):
                        os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")
        return True
    except Exception:
        return False


def _gpu_compute_type() -> str:
    """The fastest type this GPU supports: float16 needs a 20-series or newer; older cards (a GTX 1060) use int8."""
    import ctranslate2

    supported = ctranslate2.get_supported_compute_types("cuda")
    return next((t for t in ("float16", "int8_float16", "int8", "float32") if t in supported), "float32")


def _load_model() -> WhisperModel:
    """JARVIS_STT_MODEL (default base.en) on the GPU when there is one (JARVIS_STT_DEVICE=cpu forces the CPU).

    On a GTX 1060, base.en took 0.19 s a request on the GPU against 1.27 s on the CPU, just as accurate; small.en,
    distil-large-v3 and large-v3-turbo were 0.4-0.9 s and no more accurate on clear speech. The GPU model is tried
    on a second of silence before it's used: a missing CUDA DLL only shows up then.
    """
    name = os.environ.get("JARVIS_STT_MODEL", "").strip()
    if os.environ.get("JARVIS_STT_DEVICE", "auto").lower() != "cpu" and _cuda_ready():
        gpu_name = name or "base.en"
        try:
            compute = _gpu_compute_type()
            model = WhisperModel(gpu_name, device="cuda", compute_type=compute)
            list(model.transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32), beam_size=1, language="en")[0])
            print(f"[stt] {gpu_name} on the GPU ({compute})")
            return model
        except Exception as e:
            print(f"[stt] GPU speech model didn't load ({e}); using the CPU")
    return WhisperModel(name if name in CPU_MODELS else "base.en", device="cpu", compute_type="int8",
                        cpu_threads=min(8, os.cpu_count() or 4))


def _get_model() -> WhisperModel:
    global _model
    with _model_lock:
        if _model is None:
            _model = _load_model()
        return _model


def unload_model() -> None:
    """Free the speech model's memory (standby). It reloads on next use."""
    global _model
    with _model_lock:
        _model = None
    gc.collect()


def speech_threshold() -> float:
    return float(os.environ.get("JARVIS_SPEECH_THRESHOLD", "0.015"))


def _record_until_silence(
    silence_threshold: float | None = None,
    max_silence_s: float | None = None,
    max_record_s: float = 20.0,
    no_speech_timeout_s: float = 6.0,
    speech_start_blocks: int = SPEECH_START_BLOCKS,
    already_heard: list[np.ndarray] | None = None,
    early=None,
) -> np.ndarray:
    """Record from the mic until the speaker stops talking. Returns float32 mono audio.

    Speech counts as started only after ~240 ms of sustained sound, so a single click or bump
    doesn't start (and then end) a recording. The moments just before that are kept so the
    first syllable isn't clipped. `already_heard` continues a recording that began elsewhere
    (the user talking over Jarvis), so it counts as speech already started. `early(audio)`, if given, is
    called at each pause of EARLY_SILENCE_S with everything so far, so work on it can start before the pause
    is long enough to end the recording.
    """
    if silence_threshold is None:
        silence_threshold = speech_threshold()
    if max_silence_s is None:  # how long a pause means "they've finished talking"
        max_silence_s = float(os.environ.get("JARVIS_END_OF_SPEECH_S", "0.8"))
    blocks_per_s = SAMPLE_RATE / BLOCK
    max_silence_blocks = int(max_silence_s * blocks_per_s)
    early_blocks = max(1, int(EARLY_SILENCE_S * blocks_per_s))
    max_blocks = int(max_record_s * blocks_per_s)
    max_idle_blocks = int(no_speech_timeout_s * blocks_per_s)
    pre_roll: deque[np.ndarray] = deque(maxlen=PRE_ROLL_BLOCKS)
    # At a pause of JARVIS_TURN_CHECK_S, Smart Turn (voice/turn.py) judges from the sound whether they've finished:
    # finished ends the recording there, mid-thought stretches the pause to JARVIS_UNFINISHED_PAUSE_S.
    use_turn = turn.enabled()
    turn_check_blocks = max(1, int(float(os.environ.get("JARVIS_TURN_CHECK_S", "0.6")) * blocks_per_s))
    unfinished_blocks = int(float(os.environ.get("JARVIS_UNFINISHED_PAUSE_S", "2.0")) * blocks_per_s)
    limit = max_silence_blocks  # pause that ends the recording; longer once Smart Turn hears a mid-thought pause
    ended_by = "pause"

    frames: list[np.ndarray] = list(already_heard or [])
    loud_run = 0
    silence_blocks = 0
    loudest = 0.0
    i = 0
    while i < max_blocks:
        block = mic.read()
        if tts.speaking.is_set():
            # A timer or reminder is talking: that's Jarvis, not the user. Start over once it's done.
            frames.clear()
            pre_roll.clear()
            loud_run = silence_blocks = 0
            continue
        i += 1
        level = float(np.sqrt(np.mean(block ** 2)))
        loudest = max(loudest, level)
        loud = level > silence_threshold

        if frames:
            frames.append(block)
            if loud:
                silence_blocks, limit = 0, max_silence_blocks
            else:
                silence_blocks += 1
            if silence_blocks > limit:
                break
            if early is not None and silence_blocks == early_blocks < limit:
                early(np.concatenate(frames))
            if use_turn and silence_blocks == turn_check_blocks < limit:
                verdict = turn.finished(np.concatenate(frames))
                if verdict:
                    ended_by = "smart turn"
                    break
                if verdict is False:
                    limit = max(limit, unfinished_blocks)
            continue

        pre_roll.append(block)
        loud_run = loud_run + 1 if loud else 0
        if loud_run >= speech_start_blocks:
            frames.extend(pre_roll)
        elif i >= max_idle_blocks:
            break

    seconds = sum(len(f) for f in frames) / SAMPLE_RATE
    print(f"[mic] recorded {seconds:.1f}s, loudest {loudest:.3f} (speech threshold {silence_threshold}), "
          f"ended by {'time limit' if i >= max_blocks else ended_by}")
    if not frames:
        return np.zeros(0, dtype="float32")
    return np.concatenate(frames)


listening = threading.Event()  # set while recording a request (the orb shows it)


def record_until_silence(*args, **kwargs) -> np.ndarray:
    """Record from the mic until the speaker stops talking (see _record_until_silence for the arguments)."""
    listening.set()
    try:
        return _record_until_silence(*args, **kwargs)
    finally:
        listening.clear()


def listen_during_task(done: threading.Event, paused: threading.Event) -> str | None:
    """While Jarvis works on a request, catch the user speaking up ("stop", "no, the other one").

    Returns what they said, or None once `done` is set. Ignores Jarvis's own voice, and pauses while
    `paused` is set (Jarvis is waiting for a yes/no answer, which is not an interruption).
    """
    threshold = speech_threshold()
    pre_roll: deque[np.ndarray] = deque(maxlen=PRE_ROLL_BLOCKS)
    frames: list[np.ndarray] = []
    loud_run = quiet = 0
    end_after = int(0.8 * SAMPLE_RATE / BLOCK)   # short pause = they've finished the sentence
    longest = int(10 * SAMPLE_RATE / BLOCK)
    mic.flush()
    while not done.is_set():
        block = mic.read(timeout=0.2)
        if block is None:
            continue
        if paused.is_set() or tts.speaking.is_set():
            frames.clear()
            pre_roll.clear()
            loud_run = quiet = 0
            continue
        loud = float(np.sqrt(np.mean(block ** 2))) > threshold
        if frames:
            frames.append(block)
            quiet = 0 if loud else quiet + 1
            if quiet > end_after or len(frames) > longest:
                said = np.concatenate(frames)
                from voice import speaker

                text = transcribe(said) if speaker.is_user(said)[0] else ""  # others talking don't stop the task
                frames.clear()
                loud_run = quiet = 0
                if text and not done.is_set():
                    return text
            continue
        pre_roll.append(block)
        loud_run = loud_run + 1 if loud else 0
        if loud_run >= SPEECH_START_BLOCKS:
            frames.extend(pre_roll)
    return None


class Early:
    """Checks the voice and transcribes at the first short pause, while record_until_silence waits to be sure
    the user has finished. If they had, the result is ready the moment recording ends (saving the time
    transcription takes); if they carried on talking, it's thrown away and done again at the next pause."""

    def __init__(self, check_voice) -> None:
        self.check_voice = check_voice  # audio -> (is it the user, score)
        self.started: tuple[int, threading.Thread, list] | None = None

    def __call__(self, audio: np.ndarray) -> None:
        out: list = []

        def work():
            mine = self.check_voice(audio)
            out.append((mine, transcribe(audio) if mine[0] else ""))

        thread = threading.Thread(target=work, daemon=True, name="early-transcribe")
        thread.start()
        self.started = (len(audio), thread, out)

    def result(self, audio: np.ndarray, threshold: float) -> tuple[tuple, str] | None:
        """((is it the user, score), transcript) for `audio`, if the early guess covers all of it."""
        if self.started is None:
            return None
        length, thread, out = self.started
        tail = audio[length:]
        if length > len(audio) or (tail.size and float(np.sqrt(np.mean(tail ** 2))) > threshold * 0.8):
            return None  # they said more after it
        thread.join()
        return out[0] if out else None


def warm_up() -> None:
    """Run the speech model once (and load its voice detector), so the first real transcription isn't slow."""
    try:
        list(_get_model().transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32), beam_size=1, language="en",
                                     vad_filter=True)[0])
    except Exception as e:
        print(f"[stt] warm-up failed: {e}")


def transcribe(audio: np.ndarray) -> str:
    """Transcribe float32 16 kHz mono audio to text."""
    if audio.size < SAMPLE_RATE * 0.3:
        return ""
    # beam_size 1 is about 40% faster than 5 and was just as accurate on short commands.
    segments, _ = _get_model().transcribe(audio, beam_size=int(os.environ.get("JARVIS_STT_BEAM", "1")),
                                          language="en", vad_filter=True)
    return " ".join(seg.text for seg in segments).strip()
