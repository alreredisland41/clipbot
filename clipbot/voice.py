"""Text-to-speech voiceover (Microsoft Edge voices, free)."""
import asyncio
import subprocess


def duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", path], capture_output=True, text=True).stdout
    return float(out.strip() or 0)


def speak(text, voice, out_path):
    import edge_tts
    asyncio.run(edge_tts.Communicate(text, voice).save(out_path))
    return out_path, duration(out_path)
