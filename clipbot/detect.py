"""Finding the hype moments in a long VOD: loud audio spikes + chat explosions."""
import subprocess

import numpy as np

HYPE = ("LUL", "KEKW", "OMEGALUL", "LMAO", "LOL", "CLIP", "POG", "HOLY", "WTF", "NO WAY",
        "😂", "💀", "🤣", "W W", "LETS GO", "AINTNOWAY")


def audio_features(path, sr=8000):
    """Per-second sound features for the whole file:
    loud   - loudness (dB)
    jump   - biggest sudden rise in volume within that second vs the second before (jumpscares)
    scream - how much of the loud sound is in the high 'scream' range (1-3.5 kHz)
    laugh  - quick repeated bursts (3-7 per second), the 'ha-ha-ha' pattern
    """
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    fl = sr // 20                                   # 50 ms frames, 20 per second
    win = np.hanning(fl).astype(np.float32)
    freqs = np.fft.rfftfreq(512, 1 / sr)
    band = (freqs >= 1000) & (freqs <= 3500)
    hist = []                                       # recent frame loudness (dB)
    loud, jump, scream, laugh = [], [], [], []
    while True:
        b = p.stdout.read(sr * 2)
        if len(b) < 2:
            break
        a = np.frombuffer(b[: len(b) // 2 * 2], dtype=np.int16).astype(np.float32)
        loud.append(20 * np.log10(np.sqrt(np.mean(a * a)) + 1.0))
        if len(a) < fl:
            jump.append(0.0); scream.append(0.0); laugh.append(0.0)
            continue
        frames = a[: len(a) // fl * fl].reshape(-1, fl)
        fdb = 20 * np.log10(np.sqrt(np.mean(frames * frames, axis=1)) + 1.0)
        spec = np.abs(np.fft.rfft(frames * win, n=512, axis=1)) ** 2
        hb = spec[:, band].sum(axis=1) / (spec.sum(axis=1) + 1e-9)
        # jumpscare: frame loudness vs the quiet level of the previous second
        prev = np.array(hist[-20:]) if hist else fdb[:1]
        base = float(np.percentile(prev, 90))           # normal speaking level, not the gaps between words
        jump.append(float(max(0.0, (np.sort(fdb)[-2] if len(fdb) > 1 else fdb.max()) - base)))
        # scream: high-range share in the loudest frames of this second
        top = np.argsort(fdb)[-5:]
        scream.append(float(hb[top].mean()))
        hist.extend(fdb.tolist())
        hist = hist[-60:]
        # laughter: a steady ha-ha-ha rhythm (3-7 bursts a second) over the last 3 seconds.
        # Measured as how strongly the loudness repeats itself 150-330 ms later (autocorrelation);
        # normal talk is irregular, so it doesn't repeat cleanly.
        env = np.array(hist[-60:])
        if len(env) == 60 and env.std() > 4.0:
            e = env - env.mean()
            den = float((e * e).sum()) + 1e-9
            ac = [float((e[:-k] * e[k:]).sum()) / den for k in range(3, 11)]   # 2-7 bursts a second
            laugh.append(max(0.0, max(ac)))
        else:
            laugh.append(0.0)
    p.wait()
    return {k: np.array(v, dtype=np.float32) for k, v in
            (("loud", loud), ("jump", jump), ("scream", scream), ("laugh", laugh))}


def audio_loudness(path, sr=8000):
    """Loudness in dB for every second of the file."""
    return audio_features(path, sr)["loud"]


CHAT_BROKEN = {"flag": False}     # once chat replay fails, skip it for the rest of this run


def chat_activity(url, length, lag, max_minutes=10):
    """Messages per second (hype messages count extra). None if no chat replay, if it fails,
    or if it takes longer than max_minutes. The limit is a hard stop, even if chat hangs."""
    import threading
    try:
        from chat_downloader import ChatDownloader
    except ImportError:
        return None
    if CHAT_BROKEN["flag"]:
        print("    chat replay skipped (it failed earlier this run)")
        return None
    counts = np.zeros(length)
    state = {"error": None, "done": False, "stop": False}

    def work():
        try:
            for m in ChatDownloader().get_chat(url):
                if state["stop"]:
                    return
                t = m.get("time_in_seconds")
                if t is None:
                    continue
                i = int(t - lag)
                if 0 <= i < length:
                    msg = (m.get("message") or "").upper()
                    counts[i] += 1 + (1.0 if any(h in msg for h in HYPE) else 0)
        except Exception as e:  # no replay, private, rate limited...
            state["error"] = e
        finally:
            state["done"] = True

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(max_minutes * 60)
    if not state["done"]:
        state["stop"] = True
        CHAT_BROKEN["flag"] = True
        print(f"    chat replay took over {max_minutes} min - using audio only (skipping chat for the rest of this run)")
        return None
    if state["error"] is not None:
        CHAT_BROKEN["flag"] = True
        print(f"    chat replay unavailable ({type(state['error']).__name__}) - skipping chat for the rest of this run")
        return None
    return counts if counts.sum() > 50 else None


def _smooth(x, w):
    if len(x) < w:
        return np.full(len(x), x.mean()) if len(x) else x
    padded = np.pad(x, (w // 2, w - 1 - w // 2), mode="edge")   # avoid fake peaks at the ends
    return np.convolve(padded, np.ones(w) / w, mode="valid")


def _z(x):
    s = x.std()
    return (x - x.mean()) / (s if s > 0 else 1)


KINDS = ("hype", "jumpscare", "scream", "laughing", "chat")


def find_moments(loud, chat, d, feats=None):
    """Pick the best moments. Returns (start, end, score, kind) for each.
    kind = what made it stand out: hype (loud), jumpscare, scream, laughing or chat."""
    n = len(loud)
    if n < 60:
        return []
    # loudness relative to the surrounding 5 minutes, so a loud game doesn't win everything
    rel = _smooth(loud, 4) - _smooth(loud, 300)
    parts = {"hype": d["weight_audio"] * _z(rel)}
    if feats is not None:
        louder = ((loud - _smooth(loud, 300)) > 0).astype(np.float32)   # only when it's actually loud-ish
        j = feats["jump"][:n]
        # a real jumpscare = calm then suddenly MUCH louder (>= jump_db), not just a loud game sound
        big = (j >= float(d.get("jump_db", 18))).astype(np.float32)
        parts["jumpscare"] = d.get("weight_jump", 0.8) * np.clip(_z(_smooth(j, 2)), 0, 6) * louder * big
        sc = feats["scream"][:n]
        parts["scream"] = d.get("weight_scream", 0.8) * np.clip(_z(_smooth(sc, 2)), 0, 6) * louder
        la = feats["laugh"][:n]
        parts["laughing"] = d.get("weight_laugh", 1.0) * np.clip(_z(_smooth(la, 3)), 0, 6)
    if chat is not None:
        c = _smooth(chat[:n], 8)
        parts["chat"] = d["weight_chat"] * _z(c - _smooth(c, 300))
    kw = d.get("kind_weights") or {}                   # learned from what you keep vs reject
    if kw:
        parts = {k: v * float(kw.get(k, 1.0)) for k, v in parts.items()}
    score = sum(parts.values())
    before, after, gap = d["clip_before"], d["clip_after"], d["min_gap"]
    # Twitch mutes parts of past streams (copyrighted music). Those seconds are dead silent.
    # Never pick a moment that touches them - and the sudden "un-mute" isn't a jumpscare.
    muted = (np.asarray(loud) < float(d.get("mute_db", 12))).astype(np.float32)
    if muted.any():
        near = np.convolve(muted, np.ones(before + after + 1), mode="same") > 1.5
        score = np.where(near, -1e9, score)
    picks = []
    floor = float(d.get("min_moment_score", 5.0))      # skip moments that aren't clearly exciting
    for i in np.argsort(score)[::-1]:
        if len(picks) >= d["clips_per_vod"] or score[i] < floor:
            break
        if i < max(before, int(d.get("skip_start_minutes", 0) * 60)) or i > n - max(after, 15):
            # stream intros ("starting soon" music then the mic coming on) and the very end are fake hype
            continue
        if all(abs(i - p) >= gap for p in picks):
            picks.append(int(i))
    out = []
    for p in sorted(picks):
        lo, hi = max(0, p - 2), min(n, p + 3)          # what stood out around the peak
        peak = {k: float(np.max(v[lo:hi])) for k, v in parts.items()}
        special = {k: v for k, v in peak.items() if k in ("jumpscare", "scream", "laughing") and v >= 3.0}
        kind = max(special, key=special.get) if special else max(peak, key=peak.get)
        out.append((p - before, p + after, float(score[p]), kind))
    return out
