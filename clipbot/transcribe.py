"""Speech to text with word timings (faster-whisper, runs locally).

Uses the NVIDIA GPU when it works, otherwise the CPU (still fast on a modern desktop).
"""
import threading

_model = None
_lock = threading.Lock()


def _load(model_name, device):
    import logging
    logging.getLogger("huggingface_hub").setLevel(logging.ERROR)
    from faster_whisper import WhisperModel
    print(f"    loading speech-to-text model '{model_name}' (first time downloads ~1.5 GB, please wait)")
    if device in ("auto", "cuda"):
        try:
            m = WhisperModel(model_name, device="cuda", compute_type="float16")
            list(m.transcribe(_silence(), language="en")[0])     # make sure the GPU really works
            print(f"    speech-to-text: GPU ({model_name})")
            return m
        except Exception as e:
            if device == "cuda":
                raise
            print(f"    speech-to-text: GPU not usable ({str(e)[:80]}), using CPU")
    import os
    threads = max(4, min(16, (os.cpu_count() or 8) - 2))
    print(f"    speech-to-text: CPU, {threads} threads ({model_name})")
    return WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=threads)


def _silence():
    import numpy as np
    return np.zeros(16000, dtype=np.float32)


def load_audio(path, sr=16000):
    """Read audio with FFmpeg (avoids PyAV version problems)."""
    import subprocess
    import numpy as np
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(sr),
                          "-f", "s16le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(out, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe(path, model_name="small", device="auto"):
    with _lock:
        return _transcribe(path, model_name, device)


def _transcribe(path, model_name, device):
    global _model
    if _model is None:
        _model = _load(model_name, device)
    import time
    t0 = time.time()
    audio = load_audio(path)
    if len(audio) < 1600:
        return [], ""
    segments, _ = _model.transcribe(audio, word_timestamps=True, vad_filter=True)
    words, text = [], []
    for s in segments:
        text.append(s.text.strip())
        for w in s.words or []:
            if w.word.strip():
                words.append((w.start, w.end, w.word.strip()))
    print(f"    captions done in {time.time() - t0:.0f}s")
    return words, " ".join(text)
