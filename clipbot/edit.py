"""Turning a 16:9 clip into a 9:16 short: webcam on top, gameplay below, captions, voiceover."""
import json
import os
import subprocess

W, H = 1080, 1920
TOP = 640           # webcam strip height
BOT = H - TOP       # gameplay height


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", path],
                         capture_output=True, text=True).stdout
    streams = json.loads(out or "{}").get("streams", [])
    v = next((s for s in streams if s["codec_type"] == "video"), None)
    has_audio = any(s["codec_type"] == "audio" for s in streams)
    return (int(v["width"]), int(v["height"])) if v else (0, 0), has_audio


_encoder = None


def video_encoder(choice="auto"):
    """'nvenc' (NVIDIA GPU) if it works, else 'x264' (CPU)."""
    global _encoder
    if choice in ("x264", "nvenc"):
        return choice
    if _encoder is None:
        test = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=256x256:d=0.2",
                               "-c:v", "h264_nvenc", "-f", "null", "-"], capture_output=True)
        _encoder = "nvenc" if test.returncode == 0 else "x264"
        print(f"    video encoder: {'NVIDIA GPU' if _encoder == 'nvenc' else 'CPU'}")
    return _encoder


def detect_webcam(path, samples=10):
    """Guess the facecam box by finding a face that stays in the same spot. Returns pixels or None."""
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(path)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    fw, fh = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    casc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    faces = []
    for k in range(samples):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (k + 0.5) / samples))
        ok, frame = cap.read()
        if not ok:
            continue
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        found = casc.detectMultiScale(gray, 1.1, 6, minSize=(fh // 20, fh // 20))
        if len(found):
            faces.append(max(found, key=lambda f: f[2] * f[3]))
    cap.release()
    if len(faces) < samples / 3:
        return None
    x, y, w, h = np.median(np.array(faces), axis=0)
    cx, cy = x + w / 2, y + h / 2
    bw = w * 3.4
    bh = bw * TOP / W
    if bw * bh > 0.45 * fw * fh:          # face fills the screen: "just chatting", not a facecam
        return None
    bx = min(max(0, cx - bw / 2), fw - bw)
    by = min(max(0, cy - bh / 2), fh - bh)
    return _even(bx, by, bw, bh)


def gameplay_motion(path, cam_box=None, samples=24):
    """How much the gameplay moves (0 = frozen, ~10+ = busy action). Ignores the webcam area."""
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(path)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    prev, diffs = None, []
    for k in range(samples):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (k + 0.5) / samples))
        ok, frame = cap.read()
        if not ok:
            continue
        if cam_box:
            x, y, w, h = cam_box
            frame[y:y + h, x:x + w] = 0          # don't count the streamer moving around
        small = cv2.cvtColor(cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        if prev is not None:
            diffs.append(float(np.mean(cv2.absdiff(small, prev))))
        prev = small
    cap.release()
    return float(np.median(diffs)) if diffs else 99.0


def frame_db(path, t0, t1, sr=8000, fps=20):
    """Loudness (dB) every 1/20 s between t0 and t1."""
    import numpy as np
    out = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t0:.2f}", "-i", path, "-t", f"{max(0.1, t1 - t0):.2f}",
                          "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"], capture_output=True).stdout
    a = np.frombuffer(out[: len(out) // 2 * 2], dtype=np.int16).astype(np.float32)
    fl = sr // fps
    if len(a) < fl:
        return np.zeros(0)
    fr = a[: len(a) // fl * fl].reshape(-1, fl)
    return 20 * np.log10(np.sqrt((fr * fr).mean(axis=1)) + 1.0)


def dead_air_plan(path, words, t0, t1, cfg):
    """Which parts to keep: cut gaps with no talking and no sudden sounds down to a short beat.
    words are relative to the clip file. Returns [(start, end)] to keep, in clip-file seconds."""
    import numpy as np
    min_gap = float(cfg.get("silence_min", 1.2))
    beat = float(cfg.get("silence_keep", 0.35))
    db = frame_db(path, t0, t1)
    if not len(db):
        return [(t0, t1)]
    fps = 20
    active = np.zeros(len(db), bool)
    for a, b, _ in words:                                  # talking (with a little padding)
        i0, i1 = int((a - t0 - 0.15) * fps), int((b - t0 + 0.2) * fps)
        active[max(0, i0):max(0, i1)] = True
    base = float(np.median(db))
    active |= db > base + float(cfg.get("silence_event_db", 6))   # sounds that stand out (screams, bangs...)
    keep, i, n = [], 0, len(db)
    cut_from = None
    runs = []
    while i < n:                                           # find quiet runs
        if not active[i]:
            j = i
            while j < n and not active[j]:
                j += 1
            runs.append((i, j))
            i = j
        else:
            i += 1
    pos = t0
    for i, j in runs:
        a, b = t0 + i / fps, t0 + j / fps
        if b - a < min_gap or a <= t0 + 0.05 or b >= t1 - 0.05:   # short pauses and the clip edges stay
            continue
        keep.append((pos, a + beat / 2))
        pos = b - beat / 2
    keep.append((pos, t1))
    return [(a, b) for a, b in keep if b - a > 0.05]


def apply_cuts(src, out, keep):
    """Write a new clip made of only the kept parts (jump cuts)."""
    sel = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in keep)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src,
                    "-vf", f"select='{sel}',setpts=N/FRAME_RATE/TB",
                    "-af", f"aselect='{sel}',asetpts=N/SR/TB",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k", out], check=True)
    return out


def remap_words(words, keep):
    """Move caption timings to match the cut clip."""
    out, offset = [], 0.0
    for a, b in keep:
        for s, e, w in words:
            if a <= s < b:
                out.append((s - a + offset, min(e, b) - a + offset, w))
        offset += b - a
    return out


def full_cam_face(path, cam_box=None, samples=8):
    """If the MAIN picture is the streamer's face (full-screen webcam / just chatting),
    return the face's horizontal centre in pixels, else None. Faces inside the small
    webcam box don't count, and small faces (game characters far away) don't either."""
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(path)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    fh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 1
    casc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    centers, seen = [], 0
    for k in range(samples):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (k + 0.5) / samples))
        ok, frame = cap.read()
        if not ok:
            continue
        seen += 1
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = casc.detectMultiScale(gray, 1.1, 6, minSize=(fh // 7, fh // 7))
        big = []
        for (x, y, w, h) in faces:
            cx, cy = x + w / 2, y + h / 2
            if cam_box:
                bx, by, bw, bh = cam_box
                if bx <= cx <= bx + bw and by <= cy <= by + bh:
                    continue                      # that's the small webcam, not the main picture
            big.append((w * h, cx))
        if big:
            centers.append(max(big)[1])
    cap.release()
    if seen and len(centers) >= max(2, seen * 0.6) and np.std(centers) < fh * 0.15:
        return float(np.median(centers))
    return None


def choose_layout(path, cam_box, words, duration, cfg):
    """'cam' when it's mostly talking over still gameplay, otherwise 'split'."""
    if not cam_box or not cfg.get("cam_focus", True) or duration <= 0:
        return "split"
    try:
        motion = gameplay_motion(path, cam_box)
    except Exception:
        return "split"
    talk = len(words) / duration                  # words per second
    calm = motion < float(cfg.get("cam_focus_motion", 2.5))
    chatty = talk >= float(cfg.get("cam_focus_words_per_sec", 1.2))
    print(f"    gameplay motion {motion:.1f}, talking {talk:.1f} words/s -> "
          f"{'webcam focus' if calm and chatty else 'split'} layout")
    return "cam" if calm and chatty else "split"


def _even(x, y, w, h):
    return tuple(int(v) // 2 * 2 for v in (x, y, w, h))


def save_cam_reference(frame_path, box_fracs, ref_path):
    """Remember what the camera/avatar looks like (a crop of the picture you drew the box on)."""
    import cv2
    img = cv2.imread(frame_path)
    if img is None:
        return False
    h, w = img.shape[:2]
    fx, fy, fw, fh = box_fracs
    crop = img[int(fy * h):int((fy + fh) * h), int(fx * w):int((fx + fw) * w)]
    if crop.size == 0:
        return False
    cv2.imwrite(ref_path, crop)
    return True


def save_ref_from_video(path, box, ref_path):
    """Save what the webcam looks like (a crop from the middle of this clip)."""
    import cv2
    cap = cv2.VideoCapture(path)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    cap.set(cv2.CAP_PROP_POS_FRAMES, total // 2)
    ok, frame = cap.read()
    cap.release()
    if not ok:
        return False
    x, y, w, h = box
    crop = frame[y:y + h, x:x + w]
    return bool(crop.size) and cv2.imwrite(ref_path, crop)


def verify_cam(path, box, ref_path, samples=8, keep_at=0.5, move_at=0.75):
    """Check the saved camera box still shows the camera. If it clearly moved, return the new box.
    Only moves when it's very sure: strong match elsewhere, weak match in the saved spot,
    and the same new spot in most sampled frames. Otherwise keeps your box."""
    import cv2
    import numpy as np
    ref = cv2.imread(ref_path, cv2.IMREAD_GRAYSCALE)
    if ref is None:
        return box, "no reference picture - kept your box"
    cap = cv2.VideoCapture(path)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    fw_px, fh_px = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    x, y, w, h = box
    small_w = 640
    r = small_w / fw_px
    here_scores, finds = [], []
    for k in range(samples):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (k + 0.5) / samples))
        ok, frame = cap.read()
        if not ok:
            continue
        g = cv2.cvtColor(cv2.resize(frame, (small_w, int(fh_px * r)), interpolation=cv2.INTER_AREA),
                         cv2.COLOR_BGR2GRAY)
        # how well the saved spot matches the remembered camera
        tw, th = max(8, int(w * r)), max(8, int(h * r))
        t = cv2.resize(ref, (tw, th), interpolation=cv2.INTER_AREA)
        sx, sy = int(x * r), int(y * r)
        patch = g[sy:sy + th, sx:sx + tw]
        if patch.shape == t.shape:
            here_scores.append(float(cv2.matchTemplate(patch, t, cv2.TM_CCOEFF_NORMED)[0, 0]))
        # best match anywhere, allowing the camera to be a bit bigger/smaller than before
        best = (-1, None)
        for scale in (0.8, 0.9, 1.0, 1.12, 1.25):
            tw2, th2 = max(8, int(w * r * scale)), max(8, int(h * r * scale))
            if tw2 >= g.shape[1] or th2 >= g.shape[0]:
                continue
            t2 = cv2.resize(ref, (tw2, th2), interpolation=cv2.INTER_AREA)
            res = cv2.matchTemplate(g, t2, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(res)
            if mx > best[0]:
                best = (mx, (loc[0] / r, loc[1] / r, tw2 / r, th2 / r))
        if best[1]:
            finds.append(best)
    cap.release()
    if not finds:
        return box, "couldn't read the video - kept your box"
    here = float(np.median(here_scores)) if here_scores else 0.0
    if here >= keep_at:
        return box, f"camera is where you put it (match {here:.2f})"
    strong = [f for f in finds if f[0] >= move_at]
    if len(strong) < max(3, len(finds) * 0.75):
        return box, f"camera not clearly in your box (match {here:.2f}) and not found elsewhere - kept your box"
    pts = np.array([f[1] for f in strong])
    spread = float(np.max(np.std(pts[:, :2], axis=0)))
    if spread > 0.05 * fw_px:
        return box, "camera seems to move around in this clip - kept your box"
    nx, ny, nw, nh = np.median(pts, axis=0)
    return _even(nx, ny, nw, nh), f"camera MOVED - using its new spot (match {np.median([f[0] for f in strong]):.2f})"


def cam_refs_dir(work_dir, name):
    import re
    return os.path.join(work_dir, "frames", re.sub(r"[^A-Za-z0-9_-]", "_", name) + "_refs")


def _sample_gray(path, samples=8, width=640):
    import cv2
    cap = cv2.VideoCapture(path)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    fw, fh = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    r = width / max(fw, 1)
    out = []
    for k in range(samples):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (k + 0.5) / samples))
        ok, frame = cap.read()
        if ok:
            out.append((frame, cv2.cvtColor(cv2.resize(frame, (width, int(fh * r)), interpolation=cv2.INTER_AREA),
                                            cv2.COLOR_BGR2GRAY)))
    cap.release()
    return out, r, (fw, fh)


def _face_inside(frames, box):
    """True if a face shows up inside the box in at least a third of the frames."""
    import cv2
    casc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    x, y, w, h = box
    hits = 0
    for frame, _ in frames:
        crop = cv2.cvtColor(frame[y:y + h, x:x + w], cv2.COLOR_BGR2GRAY)
        if crop.size and len(casc.detectMultiScale(crop, 1.1, 5, minSize=(max(20, h // 8),) * 2)):
            hits += 1
    return hits >= max(1, len(frames) / 3)


def find_cam(path, saved_box, refs_dir, learn=True):
    """Find this streamer's camera using what you showed ClipBot (plus what it learned since).
    Returns (box or None, reason). None = not confirmed -> blurred layout, never a wrong box on top."""
    import glob
    import cv2
    import numpy as np
    refs = [cv2.imread(p, cv2.IMREAD_GRAYSCALE) for p in sorted(glob.glob(os.path.join(refs_dir, "*.png")))]
    refs = [r for r in refs if r is not None and r.size]
    frames, r, (fw, fh) = _sample_gray(path)
    if not frames:
        return None, "couldn't read the video"
    x, y, w, h = saved_box
    here, finds = [], []
    for _, g in frames:
        best_here, best = -1.0, (-1.0, None)
        for ref in refs:
            # score at the saved spot
            tw, th = max(8, int(w * r)), max(8, int(h * r))
            t = cv2.resize(ref, (tw, th), interpolation=cv2.INTER_AREA)
            sx, sy = int(x * r), int(y * r)
            patch = g[sy:sy + th, sx:sx + tw]
            if patch.shape == t.shape:
                best_here = max(best_here, float(cv2.matchTemplate(patch, t, cv2.TM_CCOEFF_NORMED)[0, 0]))
            # best spot anywhere (camera may have moved or changed size a little)
            for scale in (0.8, 0.9, 1.0, 1.12, 1.25):
                tw2, th2 = max(8, int(w * r * scale)), max(8, int(h * r * scale))
                if tw2 >= g.shape[1] or th2 >= g.shape[0]:
                    continue
                t2 = cv2.resize(ref, (tw2, th2), interpolation=cv2.INTER_AREA)
                _, mx, _, loc = cv2.minMaxLoc(cv2.matchTemplate(g, t2, cv2.TM_CCOEFF_NORMED))
                if mx > best[0]:
                    best = (mx, (loc[0] / r, loc[1] / r, tw2 / r, th2 / r))
        here.append(best_here)
        if best[1]:
            finds.append(best)
    here_med = float(np.median(here)) if here else -1
    strong = [f for f in finds if f[0] >= 0.6]
    result, reason, conf = None, "", 0.0
    if refs and len(strong) >= len(frames) * 0.6:
        pts = np.array([f[1] for f in strong])
        if float(np.max(np.std(pts[:, :2], axis=0))) <= 0.04 * fw:
            nx, ny, nw, nh = np.median(pts, axis=0)
            result, conf = _even(nx, ny, nw, nh), float(np.median([f[0] for f in strong]))
            moved = abs(nx - x) > 0.03 * fw or abs(ny - y) > 0.03 * fh
            reason = f"{'found it in a NEW spot' if moved else 'found it'} (match {conf:.2f})"
    if result is None and refs and here_med >= 0.45:
        result, conf, reason = tuple(saved_box), here_med, f"confirmed at your spot (match {here_med:.2f})"
    if result is None:
        try:
            if _face_inside(frames, tuple(saved_box)):
                result, reason = tuple(saved_box), "a face is in your box"
        except Exception:
            pass
    if result is None:
        return None, (f"couldn't confirm the camera (match {here_med:.2f}) - using the blurred layout"
                      if refs else "no camera picture saved - set it in the app (📷 Camera)")
    # learn: keep a few extra reference pictures from clips where it's clearly right
    if learn and conf >= 0.75 and len(refs) < 6:
        try:
            frame = frames[len(frames) // 2][0]
            bx, by, bw, bh = result
            crop = frame[by:by + bh, bx:bx + bw]
            if crop.size:
                os.makedirs(refs_dir, exist_ok=True)
                import time
                cv2.imwrite(os.path.join(refs_dir, f"learned_{int(time.time() * 1000)}.png"), crop)
        except Exception:
            pass
    return result, reason


def resolve_webcam(setting, path, size):
    if setting in (None, "none", False):
        return None
    if setting == "auto":
        try:
            return detect_webcam(path)
        except Exception as e:      # broken OpenCV install etc. - don't lose the short over it
            print(f"    webcam finder unavailable ({e}); using the blurred layout")
            return None
    fx, fy, fw, fh = setting
    return _even(fx * size[0], fy * size[1], fw * size[0], fh * size[1])


STYLES = [   # rotated per short so the channel doesn't look like one template
    {"name": "classic", "font": "Arial Black", "hl": "&H00FFFF&", "outline": 7, "box": False, "words": 3},
    {"name": "impact", "font": "Impact", "hl": "&H00FF66&", "outline": 6, "box": False, "words": 2},
    {"name": "boxed", "font": "Arial Black", "hl": "&H3399FF&", "outline": 14, "box": True, "words": 3},
    {"name": "clean", "font": "Segoe UI Black", "hl": "&HFFCC33&", "outline": 6, "box": False, "words": 2},
]


def pick_style(cfg, seed=None):
    import random
    if not cfg.get("rotate_styles", True):
        return dict(STYLES[0], font=cfg.get("font", "Arial Black"), hl=cfg.get("highlight_color", STYLES[0]["hl"]),
                    words=cfg.get("words_per_caption", 3))
    return dict(random.Random(seed).choice(STYLES))


def _t(s):
    s = max(0, s)
    return f"{int(s // 3600)}:{int(s % 3600 // 60):02d}:{s % 60:05.2f}"


def _clean(word):
    return word.replace("\\", "").replace("{", "").replace("}", "").upper()


def build_ass(words, path, cfg, has_cam, hook_text="", hook_len=0.0, layout="split", style=None):
    """Captions + optional text hook. Positions stay inside the safe zone
    (clear of the top ~15%, the bottom third, and the right-side buttons)."""
    st = style or pick_style(cfg)
    if layout == "cam":
        align, margin = 2, 690             # just under the big webcam, above the bottom third
    elif has_cam:
        align, margin = 8, TOP - 70        # on the seam between webcam and gameplay (~30% down)
    else:
        align, margin = 2, 730             # just under the video, ~62% down
    size = cfg.get("font_size", 88)
    hl = st["hl"]
    border, back = (3, "&H99000000") if st["box"] else (1, "&H90000000")
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Cap,{st['font']},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,{back},"
        f"-1,0,0,0,100,100,0,0,{border},{st['outline']},3,{align},90,150,{margin},1",
        f"Style: Hook,{st['font']},{int(size * 0.72)},&H00000000,&H00000000,&H00FFFFFF,&H00FFFFFF,"
        "-1,0,0,0,100,100,0,0,3,18,0,8,90,150,310,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    if hook_text:
        lines.append(f"Dialogue: 1,{_t(0)},{_t(max(hook_len, 3.2) + 0.3)},Hook,,0,0,0,,{_clean(hook_text)}")
    n = max(1, st.get("words", cfg.get("words_per_caption", 3)))
    chunks, cur = [], []
    for w in words:
        if cur and (len(cur) >= n or w[0] - cur[-1][1] > 0.7):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    pop = cfg.get("word_pop", True)
    for chunk in chunks:
        for j, (s, e, _) in enumerate(chunk):
            end = chunk[j + 1][0] if j + 1 < len(chunk) else e + 0.15
            parts = []
            for k, (_, _, t) in enumerate(chunk):
                word = _clean(t)
                if k == j:
                    if pop:   # active word pops bigger, then settles, in the highlight colour
                        parts.append(f"{{\\c{hl}\\fscx128\\fscy128\\t(0,110,\\fscx108\\fscy108)}}{word}{{\\r}}")
                    else:
                        parts.append(f"{{\\c{hl}}}{word}{{\\c&HFFFFFF&}}")
                else:
                    parts.append(word)
            lines.append(f"Dialogue: 0,{_t(s)},{_t(end)},Cap,,0,0,0,,{' '.join(parts)}")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def add_text_card(path, text, cfg, seconds=3.5):
    """Burn your own line ("your take") onto a finished short for its first few seconds."""
    workdir = os.path.dirname(os.path.abspath(path))
    st = pick_style(cfg, seed=path)
    size = cfg.get("font_size", 88)
    ass = os.path.join(workdir, "card.ass")
    with open(ass, "w", encoding="utf-8") as f:
        f.write("\n".join([
            "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0", "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding",
            f"Style: Card,{st['font']},{int(size * 0.72)},&H00000000,&H00000000,&H0033FFFF,&H0033FFFF,"
            "-1,0,0,0,100,100,0,0,3,18,0,8,90,150,440,1",   # yellow box, below any AI hook line
            "", "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            f"Dialogue: 2,{_t(0)},{_t(seconds)},Card,,0,0,0,,{_clean(text)}",
        ]) + "\n")
    tmp = os.path.join(workdir, "short_card.mp4")
    if video_encoder(cfg.get("encoder", "auto")) == "nvenc":
        venc = ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
    else:
        venc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", os.path.abspath(path), "-vf", "ass=card.ass",
                    *venc, "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", tmp],
                   cwd=workdir, check=True)
    os.replace(tmp, path)
    os.remove(ass)


def zoom_beats(src, trim_start=0.0, duration=None, max_beats=6):
    """Timestamps (relative to the clip) of the most exciting audio spikes - where to punch in."""
    import numpy as np
    cmd = ["ffmpeg", "-v", "error"]
    if trim_start > 0:
        cmd += ["-ss", f"{trim_start:.2f}"]
    if duration:
        cmd += ["-t", f"{duration:.2f}"]
    cmd += ["-i", os.path.abspath(src), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"]
    try:
        raw = subprocess.run(cmd, capture_output=True).stdout
    except Exception:
        return []
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    if a.size < 8000:
        return []
    hop = 800                                            # 0.1s frames
    energy = np.array([np.sqrt((a[i:i+hop]**2).mean() + 1)
                       for i in range(0, len(a) - hop, hop)])
    k = np.ones(20) / 20
    base = np.maximum(np.convolve(energy, k, mode="same"), 1.0)
    jump = (energy - base) / base                        # how much louder than the recent average
    beats, i = [], 2
    while i < len(jump) - 1:
        if jump[i] > 0.8 and jump[i] >= jump[i-1] and jump[i] >= jump[i+1]:
            beats.append((jump[i], i * 0.1))
            i += 8                                        # don't stack punches within 0.8s
        else:
            i += 1
    beats.sort(reverse=True)
    return sorted(t for _, t in beats[:max_beats])


def dynamic_reframe(src, out, cfg, pop_times=None, trim_start=0.0, duration=None, zoom_amp=0.12):
    """Follow the subject (face if found, else the moving action) with a smoothed 9:16 crop that
    punches in on the big moments. Writes a 1080x1920 video with NO captions and NO audio.
    Returns True on success, False if it couldn't (caller falls back to the normal render)."""
    import cv2
    import numpy as np
    try:
        casc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        cap = cv2.VideoCapture(os.path.abspath(src))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30
        sw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        sh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        start_f = int(trim_start * fps)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) - start_f
        if duration:
            total = min(total, int(duration * fps))
        if total < 5 or sw < 2 or sh < 2:
            cap.release(); return False
        step = max(1, int(round(fps / 6)))
        cxs, cys, ths, prev = [], [], [], None
        cap.set(cv2.CAP_PROP_POS_FRAMES, start_f)
        idx = 0
        while idx < total:
            ok, fr = cap.read()
            if not ok:
                break
            if idx % step == 0:
                cx, cy, th, prev = _subject(fr, prev, casc, sw, sh)
                cxs.append(cx); cys.append(cy); ths.append(th)
            idx += 1
        cap.release()
        if len(cxs) < 2:
            return False
        cxs, cys, ths = _ema(cxs, 0.15), _ema(cys, 0.15), _ema(ths, 0.08)

        def samp(arr, i):
            p = i / step
            a = min(int(p), len(arr) - 1); b = min(a + 1, len(arr) - 1); f = p - a
            return arr[a] * (1 - f) + arr[b] * f

        pops = pop_times or []
        enc = (["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
               if video_encoder(cfg.get("encoder", "auto")) == "nvenc"
               else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"])
        proc = subprocess.Popen(
            ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
             "-s", f"{W}x{H}", "-r", f"{fps:.3f}", "-i", "pipe:0", "-an",
             *enc, "-pix_fmt", "yuv420p", "-movflags", "+faststart", os.path.abspath(out)],
            stdin=subprocess.PIPE)
        cap = cv2.VideoCapture(os.path.abspath(src))
        cap.set(cv2.CAP_PROP_POS_FRAMES, start_f)
        idx = 0
        while idx < total:
            ok, fr = cap.read()
            if not ok:
                break
            t = idx / fps
            cx, cy, bh = samp(cxs, idx), samp(cys, idx), samp(ths, idx)
            pulse = min(1.0, sum(np.exp(-((t - tp) / 0.22) ** 2) for tp in pops))
            ch = bh * (1 - zoom_amp * pulse)
            ch = max(sh * 0.45, min(sh, ch)); cw = ch * W / H
            if cw > sw:
                cw = sw; ch = cw * H / W
            x = int(min(max(0, cx - cw / 2), sw - cw))
            y = int(min(max(0, cy - ch / 2), sh - ch))
            crop = fr[y:y + int(ch), x:x + int(cw)]
            if crop.size:
                proc.stdin.write(cv2.resize(crop, (W, H)).tobytes())
            idx += 1
        cap.release(); proc.stdin.close(); proc.wait()
        return proc.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 1000
    except Exception as e:
        print(f"    dynamic reframe failed ({e}); using the normal layout")
        return False


def _subject(frame, prev_small, casc, sw, sh):
    import cv2
    import numpy as np
    g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    faces = casc.detectMultiScale(g, 1.1, 5, minSize=(max(60, sh // 14),) * 2)
    small = cv2.resize(g, (max(1, sw // 8), max(1, sh // 8)))
    if len(faces):
        x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
        return x + w / 2, y + h / 2, min(sh, h / 0.42), small
    cx, cy, th = sw / 2, sh * 0.45, sh * 0.82          # default: centred, mild zoom
    if prev_small is not None:
        d = cv2.absdiff(small, prev_small)
        d[d < 18] = 0
        if d.sum() > small.size * 2:                   # enough motion to trust a centroid
            ys, xs = np.nonzero(d)
            wsum = d[ys, xs].astype(np.float32)
            cx = float((xs * wsum).sum() / wsum.sum()) * 8
            cy = float((ys * wsum).sum() / wsum.sum()) * 8
    return cx, cy, th, small


def _ema(vals, a):
    out, s = [], vals[0]
    for v in vals:
        s = a * v + (1 - a) * s
        out.append(s)
    return out


def render_dynamic(src, out, words, cfg, hook_text="", hook_audio=None, hook_len=0.0, duck=0.25,
                   style=None, trim_start=0.0, duration=None, pop_times=None):
    """The TikTok-style render: subject-following punch-in zoom, then word-pop captions on top."""
    workdir = os.path.dirname(os.path.abspath(out))
    reframed = os.path.join(workdir, "reframed.mp4")
    if not dynamic_reframe(src, reframed, cfg, pop_times, trim_start, duration):
        return False
    build_ass(words, os.path.join(workdir, "captions.ass"), cfg, False, hook_text, hook_len, "split", style)
    _, has_audio = probe(src)
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", os.path.abspath(reframed)]
    if trim_start > 0:
        cmd += ["-ss", f"{trim_start:.2f}"]
    cmd += ["-i", os.path.abspath(src)]                 # second input just for its audio
    graph = "[0:v]ass=captions.ass[v]"
    amap = None
    if hook_audio and has_audio:
        cmd += ["-i", os.path.abspath(hook_audio)]
        graph += (f";[1:a]volume='if(lt(t,{hook_len + 0.3:.2f}),{duck},1)':eval=frame[a0];"
                  f"[2:a]volume=1.5[a1];[a0][a1]amix=inputs=2:duration=first:normalize=0[a]")
        amap = "[a]"
    elif has_audio:
        amap = "1:a"
    cmd += ["-filter_complex", graph, "-map", "[v]"]
    if amap:
        cmd += ["-map", amap, "-c:a", "aac", "-b:a", "160k"]
    enc = (["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
           if video_encoder(cfg.get("encoder", "auto")) == "nvenc"
           else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"])
    length = min(float(cfg.get("max_seconds", 59)), duration or 1e9)
    cmd += ["-t", f"{length:.2f}", "-r", "30", *enc, "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", os.path.abspath(out)]
    subprocess.run(cmd, cwd=workdir, check=True)
    try:
        os.remove(reframed)
    except OSError:
        pass
    return True


def render(src, out, words, cam_box, cfg, hook_text="", hook_audio=None, hook_len=0.0, duck=0.25,
           layout="split", style=None, trim_start=0.0, duration=None, face_x=None):
    """words must already be relative to trim_start."""
    workdir = os.path.dirname(os.path.abspath(out))
    if not cam_box and layout != "fullcam":
        layout = "split"
    build_ass(words, os.path.join(workdir, "captions.ass"), cfg, cam_box is not None, hook_text, hook_len,
              layout, style)
    (sw, sh), has_audio = probe(src)

    if layout == "fullcam" and sh <= sw:
        # full-screen webcam: one vertical crop centred on the streamer (no duplicate on top)
        build_ass(words, os.path.join(workdir, "captions.ass"), cfg, False, hook_text, hook_len, "split", style)
        cw = int(sh * W / H) // 2 * 2
        cx = int(min(max(0, (face_x or sw / 2) - cw / 2), sw - cw)) // 2 * 2
        v = (f"[0:v]crop={cw}:{sh}:{cx}:0,scale={W}:{H},setsar=1,ass=captions.ass[v]")
    elif sh > sw:
        # already vertical (e.g. filmed on a phone): just fill the screen
        layout = "vertical"
        build_ass(words, os.path.join(workdir, "captions.ass"), cfg, False, hook_text, hook_len, "split", style)
        v = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,"
             f"ass=captions.ass[v]")
    elif layout == "cam":
        # webcam big in the middle (cropped to 4:3), a blurred copy of it filling the background
        x, y, w, h = cam_box
        cw = min(w, int(h * 4 / 3)) // 2 * 2
        cx = x + (w - cw) // 2
        FH = W * 3 // 4
        v = (f"[0:v]crop={cw}:{h}:{cx}:{y},split[c1][c2];"
             f"[c1]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
             f"boxblur=30:6,eq=brightness=-0.2[bg];"
             f"[c2]scale={W}:{FH},setsar=1[fg];"
             f"[bg][fg]overlay=0:(H-h)/2-310,setsar=1,ass=captions.ass[v]")
    elif cam_box:
        x, y, w, h = cam_box
        v = (f"[0:v]crop={w}:{h}:{x}:{y},scale={W}:{TOP}:force_original_aspect_ratio=increase,"
             f"crop={W}:{TOP},setsar=1[cam];"
             f"[0:v]crop='trunc(ih*{W}/{BOT}/2)*2':ih,scale={W}:{BOT},setsar=1[game];"
             f"[cam][game]vstack=inputs=2,ass=captions.ass[v]")
    else:
        v = (f"[0:v]split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
             f"boxblur=25:5,eq=brightness=-0.15[bg];[b]scale={W}:-2[fg];"
             f"[bg][fg]overlay=(W-w)/2:(H-h)/2-160,setsar=1,ass=captions.ass[v]")

    cmd = ["ffmpeg", "-y", "-v", "error"]
    if trim_start > 0:
        cmd += ["-ss", f"{trim_start:.2f}"]
    cmd += ["-i", os.path.abspath(src)]
    graph = v
    amap = None
    if hook_audio and has_audio:
        cmd += ["-i", os.path.abspath(hook_audio)]
        graph += (f";[0:a]volume='if(lt(t,{hook_len + 0.3:.2f}),{duck},1)':eval=frame[a0];"
                  f"[1:a]volume=1.5[a1];[a0][a1]amix=inputs=2:duration=first:normalize=0[a]")
        amap = "[a]"
    elif has_audio:
        amap = "0:a"
    cmd += ["-filter_complex", graph, "-map", "[v]"]
    if amap:
        cmd += ["-map", amap, "-c:a", "aac", "-b:a", "160k"]
    if video_encoder(cfg.get("encoder", "auto")) == "nvenc":
        venc = ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
    else:
        venc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]
    length = min(float(cfg.get("max_seconds", 59)), duration or 1e9)
    cmd += ["-t", f"{length:.2f}", "-r", "30", *venc,
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", os.path.abspath(out)]
    subprocess.run(cmd, cwd=workdir, check=True)
    return out
