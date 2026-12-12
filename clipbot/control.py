"""Shared state between the bot loop and the phone dashboard."""
import collections
import json
import os
import threading
import time

LOG = collections.deque(maxlen=500)
wake = threading.Event()          # set by the phone to start a check right away
jobs_wake = threading.Event()     # set when a clip request arrives from the phone
state = {"activity": "starting up", "next_run": None, "force": False, "log_file": None}
_lock = threading.Lock()
upload_lock = threading.Lock()     # only one upload run at a time


def log(*a):
    line = time.strftime("[%H:%M:%S] ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    with _lock:
        LOG.append(line)
        path = state.get("log_file")
        if path:
            try:
                if os.path.exists(path) and os.path.getsize(path) > 5_000_000:
                    with open(path, encoding="utf-8", errors="ignore") as f:
                        keep = f.readlines()[-5000:]
                    with open(path, "w", encoding="utf-8") as f:
                        f.writelines(keep)
                with open(path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass


def activity(text):
    state["activity"] = text


def is_paused(db):
    return db.get_meta("paused", "0") == "1"


def require_approval(cfg, db):
    v = db.get_meta("require_approval")
    if v is not None:
        return v == "1"
    return bool(cfg["upload"].get("require_approval", False))


def all_streamers(cfg, db):
    disabled = set(json.loads(db.get_meta("disabled_streamers", "[]")))
    out = [dict(s, source="config") for s in cfg.get("streamers") or []]
    names = {s["name"].lower() for s in out}
    out += [dict(s, source="phone") for s in db.extra_streamers() if s["name"].lower() not in names]
    cams = json.loads(db.get_meta("webcam_overrides", "{}"))
    for s in out:
        if s["name"] in cams:
            s["webcam"] = cams[s["name"]]
        s["enabled"] = s["name"] not in disabled
        s["approved"] = bool(str(s.get("permission", "")).strip())
    return out


def my_videos_folder(cfg):
    folder = os.path.abspath((cfg.get("my_videos") or {}).get("folder", "my_videos"))
    os.makedirs(folder, exist_ok=True)
    return folder


def own_streamer(cfg, db, name, last_file=None):
    """The 'streamer' entry for your own videos (you always have permission for your own stuff)."""
    name = (name or (cfg.get("my_videos") or {}).get("name") or "my clips").strip()[:40]
    existing = {x["name"]: x for x in db.extra_streamers()}.get(name, {})
    s = dict(existing, name=name, permission="my own video", local=True, twitch="", kick="", youtube="",
             credit=existing.get("credit", ""))
    if last_file:
        s["last_file"] = last_file
    db.save_streamer(s)
    db.set_meta("my_name", name)
    return name
