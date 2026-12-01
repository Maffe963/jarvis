"""Has the user finished talking, or only paused mid-thought?

Smart Turn v3.2 (pipecat-ai/smart-turn, BSD-2 licence) is a small CPU model that judges this from the sound itself
(intonation, a trailing "um", a cut-off word), not from a fixed length of silence. record_until_silence asks it at
a short pause: finished = stop recording now; not finished = wait up to JARVIS_UNFINISHED_PAUSE_S instead.

The 8 MB model file is downloaded once (pinned revision) to memory/models/. JARVIS_SMART_TURN=off goes back to the
fixed pause (JARVIS_END_OF_SPEECH_S).
"""
import os
import threading
import urllib.request

import numpy as np

SAMPLE_RATE = 16000
SECONDS = 8  # the model looks at the last 8 s
MODEL_URL = ("https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/"
             "f766f81d3cfdf7737ac64aad813d91bbfd56bf93/smart-turn-v3.2-cpu.onnx")
MODEL_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "memory", "models",
                          "smart-turn-v3.2-cpu.onnx")

_session = None
_features = None
_failed = False
_load_lock = threading.Lock()


def enabled() -> bool:
    return os.environ.get("JARVIS_SMART_TURN", "on").strip().lower() not in ("off", "0", "false", "no")


def threshold() -> float:
    return float(os.environ.get("JARVIS_TURN_THRESHOLD", "0.5"))


def _load() -> bool:
    global _session, _features, _failed
    with _load_lock:
        if _session is not None or _failed:
            return _session is not None
        try:
            import onnxruntime as ort
            from faster_whisper.feature_extractor import FeatureExtractor

            if not os.path.exists(MODEL_PATH):
                os.makedirs(os.path.dirname(MODEL_PATH), exist_ok=True)
                with urllib.request.urlopen(MODEL_URL, timeout=20) as resp, open(MODEL_PATH + ".part", "wb") as f:
                    f.write(resp.read())  # 8 MB; the timeout means a stalled download can't hang start-up
                os.replace(MODEL_PATH + ".part", MODEL_PATH)
            options = ort.SessionOptions()
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            options.inter_op_num_threads = 1
            options.intra_op_num_threads = 2
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            _session = ort.InferenceSession(MODEL_PATH, sess_options=options, providers=["CPUExecutionProvider"])
            _features = FeatureExtractor(feature_size=80, chunk_length=SECONDS)
            return True
        except Exception as e:
            print(f"[turn] Smart Turn unavailable ({e}); using the fixed pause")
            _failed = True
            return False


def warm_up() -> None:
    if enabled() and _load():
        probability(np.zeros(SAMPLE_RATE, dtype=np.float32))


def probability(audio: np.ndarray) -> float | None:
    """How likely it is that the user has finished (0-1), from float32 16 kHz mono audio. None if unavailable."""
    if not enabled() or not _load():
        return None
    n = SECONDS * SAMPLE_RATE
    audio = audio[-n:].astype(np.float32)
    audio = np.pad(audio, (n - len(audio), 0))  # silence in front, as the model was trained
    # Same features as transformers' WhisperFeatureExtractor(chunk_length=8, do_normalize=True), which Smart Turn's
    # own inference.py uses: normalise the waveform, then Whisper's log-mel spectrogram (80 x 800).
    audio = (audio - audio.mean()) / np.sqrt(audio.var() + 1e-7)
    features = _features(audio, padding=0)[None].astype(np.float32)
    return float(_session.run(None, {"input_features": features})[0].reshape(-1)[0])


def finished(audio: np.ndarray) -> bool | None:
    """True if the user sounds finished, False if they paused mid-thought, None if the model isn't available."""
    p = probability(audio)
    return None if p is None else p >= threshold()
