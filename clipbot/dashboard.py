"""The phone control panel: a small password-protected web app served from your PC."""
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from clipbot import control
from clipbot.db import DB

STATIC = os.path.join(os.path.dirname(__file__), "static")



def _size(path):
    """File size, or 0 if the file vanished (downloads delete temp pieces constantly)."""
    try:
        return os.path.getsize(path)
    except OSError:
        return 0

def parse_time(v):
    """'1:02:03', '62:03', '3723' or '' -> seconds or None."""
    v = (v or "").strip()
    if not v:
        return None
    if not re.fullmatch(r"\d+(:\d{1,2}){0,2}(\.\d+)?", v):
        raise ValueError(f"can't read time '{v}' - use like 1:02:03")
    secs = 0.0
    for part in v.split(":"):
        secs = secs * 60 + float(part)
    return secs


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


class Handler(BaseHTTPRequestHandler):
    cfg = None
    db_path = None
    cookie_value = None
    password = None
    server_version = "ClipBot"

    def log_message(self, *a):
        pass

    # ---------- helpers ----------
    def db(self):
        return DB(self.db_path)

    def authed(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "cb" and hmac.compare_digest(v, self.cookie_value):
                return True
        return False

    def send(self, code, body=b"", ctype="application/json", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def static(self, name, ctype):
        with open(os.path.join(STATIC, name), "rb") as f:
            self.send(200, f.read(), ctype)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        if "json" in (self.headers.get("Content-Type") or ""):
            return json.loads(raw or b"{}")
        return {k: v[0] for k, v in parse_qs(raw.decode()).items()}

    def send_video(self, path, download_name=None):
        size = os.path.getsize(path)
        rng = None if download_name else self.headers.get("Range")
        start, end = 0, size - 1
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m and m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            elif m and m.group(2):
                start = max(0, size - int(m.group(2)))
            if start > end or start >= size:
                return self.send(416, "", "text/plain", {"Content-Range": f"bytes */{size}"})
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        if download_name:
            from urllib.parse import quote
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(download_name)}")
        self.send_header("Content-Length", str(end - start + 1))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionError, OSError):
            pass  # phone stopped watching early - normal

    # ---------- GET ----------
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/manifest.json":
            return self.static("manifest.json", "application/manifest+json")
        if path == "/icon.png":
            return self.static("icon.png", "image/png")
        if path == "/login":
            return self.static("login.html", "text/html; charset=utf-8")
        if not self.authed():
            if path.startswith("/api") or path.startswith("/video"):
                return self.send(401, {"error": "login"})
            return self.send(302, "", "text/plain", {"Location": "/login"})

        db = self.db()
        if path == "/":
            return self.static("index.html", "text/html; charset=utf-8")
        if path == "/api/status":
            return self.send(200, self.status(db))
        if path == "/api/shorts":
            return self.send(200, self.shorts(db))
        if path == "/api/logs":
            return self.send(200, {"lines": list(control.LOG)[-300:]})
        if path == "/api/streamers":
            return self.send(200, control.all_streamers(self.cfg, db))
        if path == "/api/jobs":
            return self.send(200, db.recent_jobs())
        if path == "/api/campaigns":
            return self.send(200, self.campaigns_list(db))
        m = re.fullmatch(r"/api/campaigns/(\d+)/clips", path)
        if m:
            return self.send(200, self.campaign_clips(db, int(m.group(1))))
        m = re.fullmatch(r"/api/streamers/(.+)/frame", path)
        if m:
            from urllib.parse import unquote
            from clipbot import sources
            name = unquote(m.group(1))
            st = {x["name"]: x for x in control.all_streamers(self.cfg, db)}.get(name)
            if not st:
                return self.send(404, {"error": "unknown streamer"})
            folder = os.path.join(self.cfg["work_dir"], "frames")
            os.makedirs(folder, exist_ok=True)
            img = os.path.join(folder, re.sub(r"[^A-Za-z0-9_-]", "_", name) + "_frame.jpg")
            fresh = "refresh" in (urlparse(self.path).query or "")
            try:
                if fresh or not os.path.exists(img):
                    sources.latest_frame(st, img, random_spot=fresh)
            except Exception as e:
                return self.send(502, {"error": str(e)[:200]})
            with open(img, "rb") as f:
                return self.send(200, f.read(), "image/jpeg")
        m = re.fullmatch(r"/video/(\d+)", path)
        if m:
            c = db.get_clip(int(m.group(1)))
            if not c or c["file_deleted"] or not os.path.exists(c["path"] or ""):
                return self.send(404, {"error": "file is gone"})
            if "download" in (urlparse(self.path).query or ""):
                nice = re.sub(r'[\\/:*?"<>|]+', "", c["title"] or f"short {c['id']}").strip()[:80] or "short"
                return self.send_video(c["path"], nice + ".mp4")
            return self.send_video(c["path"])
        self.send(404, {"error": "not found"})

    do_HEAD = do_GET

    def status(self, db):
        up = self.cfg["upload"]
        work = self.cfg["work_dir"]
        disk = sum(_size(os.path.join(r, f)) for r, _, fs in os.walk(work) for f in fs)
        nr = control.state.get("next_run")
        need = control.require_approval(self.cfg, db)
        waiting = db.c.execute("SELECT COUNT(*) FROM clips WHERE file_deleted=0 AND approval='auto' "
                               "AND youtube_id IS NULL AND tiktok_id IS NULL").fetchone()[0]
        from clipbot import updater, learn
        v = updater.current_version()
        return {
            "version": {"message": v.get("message", ""), "installed": v.get("installed", ""),
                        "auto": bool((self.cfg.get("auto_update") or {}).get("repo"))},
            "learned": learn.summary(db),
            "my_name": db.get_meta("my_name") or (self.cfg.get("my_videos") or {}).get("name") or "",
            "paused": control.is_paused(db),
            "activity": control.state.get("activity"),
            "next_run_in": max(0, int(nr - time.time())) if nr else None,
            "require_approval": need,
            "waiting_approval": waiting if need else 0,
            "stats": db.stats(),
            "disk_mb": round(disk / 1e6, 1),
            "uploads": {p: {"enabled": up[p]["enabled"], "today": db.uploads_last_day(p),
                            "limit": up[p]["max_per_day"]} for p in ("youtube", "tiktok")},
            "recent": list(control.LOG)[-6:],
        }

    def add_hashtags(self, db, cid):
        """On approval, refresh the clip's hashtags for reach (campaign clips keep their own)."""
        from clipbot import writer
        c = db.get_clip(cid)
        if not c or c["campaign_id"]:                        # campaign captions stay compliant, untouched
            return
        is_local = not str(c["video"] or "").startswith(("twitch:", "kick:", "yt:"))
        base = [t for t in (c["tags"] or "").split(",") if t]
        tags = writer.choose_hashtags(c["title"], c["kind"] or "", c["streamer"], "", is_local, base)
        # keep the written part of the description, swap the hashtag line at the end
        body = "\n".join(ln for ln in (c["description"] or "").split("\n") if not ln.strip().startswith("#"))
        desc = body.rstrip() + "\n\n" + " ".join(tags)
        db.set_clip_fields(cid, description=desc, tags=",".join(t.lstrip("#") for t in tags))

    def campaigns_list(self, db):
        from clipbot import campaigns
        out = []
        for c in db.campaigns():
            clips = db.campaign_clips(c["id"])
            out.append({
                "id": c["id"], "name": c["name"], "data": c["data"],
                "counts": {
                    "made": len(clips),
                    "approved": sum(1 for x in clips if x["approval"] == "approved"),
                    "rejected": sum(1 for x in clips if x["approval"] == "rejected"),
                    "posted": sum(1 for x in clips if x["published_url"]),
                    "submitted": sum(1 for x in clips if x["submitted"]),
                },
                "payout": campaigns.payout_summary(clips, c["data"]),
            })
        return out

    def campaign_clips(self, db, cid):
        from clipbot import campaigns
        c = db.get_campaign(cid)
        if not c:
            return []
        out = []
        for x in db.campaign_clips(cid):
            out.append({k: x[k] for k in ("id", "title", "created_at", "approval", "published_url",
                                          "views", "submitted", "audience_pct", "warn", "posted_at")}
                       | {"has_file": not x["file_deleted"] and os.path.exists(x["path"] or ""),
                          "earnings": round(campaigns.earnings(x["views"], c["data"]), 2),
                          "length": round((x["end"] or 0) - (x["start"] or 0), 1)})
        return out

    def shorts(self, db):
        out = []
        for c in db.recent_clips():
            if c.get("campaign_id"):          # campaign clips live in the Paid tab, not here
                continue
            out.append({k: c[k] for k in ("id", "streamer", "title", "created_at", "youtube_id",
                                          "tiktok_id", "approval", "youtube_tries", "tiktok_tries")}
                       | {"has_file": not c["file_deleted"] and os.path.exists(c["path"] or "")})
        return out

    # ---------- POST ----------
    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/login":
            pw = self.body().get("password", "")
            if hmac.compare_digest(pw.encode(), self.password.encode()):
                return self.send(302, "", "text/plain", {
                    "Location": "/",
                    "Set-Cookie": f"cb={self.cookie_value}; Max-Age=31536000; Path=/; HttpOnly; SameSite=Strict"})
            time.sleep(1.5)     # slow down guessing
            return self.send(302, "", "text/plain", {"Location": "/login?wrong=1"})
        if not self.authed():
            return self.send(401, {"error": "login"})
        if path == "/api/upload":
            return self.upload()
        try:
            data = self.body()
            return self.send(200, self.action(path, data, self.db()) or {"ok": True})
        except ValueError as e:
            return self.send(400, {"error": str(e)})

    def upload(self):
        """Receive one of your own videos and queue it."""
        from urllib.parse import unquote
        from clipbot import sources
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw_name = unquote(self.headers.get("X-Filename") or "video.mp4")
            base, ext = os.path.splitext(os.path.basename(raw_name))
            ext = ext.lower() if ext.lower() in sources.VIDEO_EXTS else ".mp4"
            base = re.sub(r"[^A-Za-z0-9 _-]+", "", base).strip()[:60] or "video"
            if n <= 0:
                raise ValueError("pick a video file first")
            folder = control.my_videos_folder(self.cfg)
            import shutil as _sh
            if _sh.disk_usage(folder).free < n + 2e9:
                raise ValueError("not enough free disk space on your PC for that video")
            final = os.path.join(folder, f"{base}{ext}")
            k = 1
            while os.path.exists(final):
                k += 1
                final = os.path.join(folder, f"{base} {k}{ext}")
            tmp = final + ".uploading"
            left = n
            with open(tmp, "wb") as f:
                while left > 0:
                    chunk = self.rfile.read(min(1 << 20, left))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
            if left > 0:
                os.remove(tmp)
                raise ValueError("upload got cut off - try again")
            os.replace(tmp, final)
            start = parse_time(unquote(self.headers.get("X-Start") or ""))
            end = parse_time(unquote(self.headers.get("X-End") or ""))
            if start is not None and end is None:
                end = start + 40
            if start is not None and not (0 < end - start <= 180):
                raise ValueError("end must be after start, and at most 3 minutes later")
            count = int(self.headers.get("X-Count") or 0)
            db = self.db()
            name = control.own_streamer(self.cfg, db, unquote(self.headers.get("X-Name") or ""), final)
            jid = db.add_job(final, name, start, end, count)
            control.log(f"📱 uploaded {os.path.basename(final)} ({n / 1e6:.0f} MB) - request #{jid} queued")
            control.jobs_wake.set()
            return self.send(200, {"ok": True, "job": jid, "name": name})
        except ValueError as e:
            return self.send(400, {"error": str(e)})

    def action(self, path, data, db):
        if path == "/api/pause":
            db.set_meta("paused", "1" if data.get("paused") else "0")
            control.log("⏸ paused from phone" if data.get("paused") else "▶ resumed from phone")
            if not data.get("paused"):
                control.state["force"] = True
            control.wake.set()
            return
        if path == "/api/run-now":
            control.state["force"] = True
            control.wake.set()
            control.log("📱 check requested from phone")
            return
        if path == "/api/update":
            control.state["update_now"] = True
            control.wake.set()
            act = control.state.get("activity") or ""
            control.log("📱 checking for updates" + ("" if act in ("idle", "paused") else
                        f" - ClipBot is busy ({act}), it will check as soon as that's done"))
            return
        if path == "/api/approval":
            db.set_meta("require_approval", "1" if data.get("required") else "0")
            return
        if path == "/api/clip":
            url = re.split(r"[\s\[\]()<>]", (data.get("url") or "").strip())[0]   # drop pasted junk
            if not re.match(r"https?://", url):
                raise ValueError("paste a full link starting with https://")
            names = {s["name"]: s for s in control.all_streamers(self.cfg, db)}
            s = names.get(data.get("streamer"))
            if not s:
                raise ValueError("pick a streamer from your list")
            if not s["approved"]:
                raise ValueError(f"{s['name']} has no permission note yet")
            start, end = parse_time(data.get("start")), parse_time(data.get("end"))
            if start is not None and end is None:
                end = start + 40
            if end is not None and start is None:
                raise ValueError("add a start time too")
            if start is not None and not (0 < end - start <= 180):
                raise ValueError("end must be after start, and at most 3 minutes later")
            jid = db.add_job(url, s["name"], start, end)
            control.log(f"📱 clip request #{jid} queued: {url}")
            control.jobs_wake.set()
            return {"ok": True, "job": jid}
        if path == "/api/campaigns":                     # add a new campaign (no code change needed)
            name = (data.get("name") or "").strip()[:120]
            if not name:
                raise ValueError("give the campaign a name")
            d = {
                "active": True,
                "source_url": (data.get("source_url") or "").strip(),
                "source_path": (data.get("source_path") or "").strip(),
                "episode_label": (data.get("episode_label") or name)[:120],
                "hashtags": [h if h.startswith("#") else "#" + h
                             for h in re.split(r"[,\s]+", (data.get("hashtags") or "").strip()) if h],
                "mention": (data.get("mention") or "").strip(),
                "submit_url": (data.get("submit_url") or "").strip(),
                "platforms": [p.strip() for p in re.split(r"[,\s]+", (data.get("platforms") or "tiktok,instagram")) if p.strip()],
                "pay_per_1k": float(data.get("pay_per_1k") or 1.0),
                "min_payout": float(data.get("min_payout") or 0),
                "max_payout": float(data.get("max_payout") or 0) or 1e9,
                "min_len": float(data.get("min_len") or 7),
                "target_min": float(data.get("target_min") or 20),
                "target_max": float(data.get("target_max") or 45),
                "shorts_per_episode": int(data.get("shorts_per_episode") or 6),
                "banned_terms": [b.strip() for b in re.split(r"[,]+", (data.get("banned_terms") or "")) if b.strip()],
                "no_political": bool(data.get("no_political", False)),
                "rules": [r.strip() for r in (data.get("rules") or "").split("\n") if r.strip()],
            }
            cid = db.add_campaign(name, d)
            control.log(f"🎯 new campaign added: {name}")
            return {"ok": True, "id": cid}
        m = re.fullmatch(r"/api/campaigns/(\d+)", path)
        if m:                                            # edit a campaign's fields (merge)
            cid = int(m.group(1))
            c = db.get_campaign(cid)
            if not c:
                raise ValueError("campaign not found")
            d = c["data"]
            if "source_url" in data:                     # new link: forget the old download + error
                new_url = (data["source_url"] or "").strip()
                if new_url != d.get("source_url", ""):
                    d["source_path"] = ""
                    d["last_error"] = ""
                d["source_url"] = new_url
            for k in ("source_path", "mention", "submit_url", "episode_label"):
                if k in data:
                    d[k] = (data[k] or "").strip()
            for k in ("pay_per_1k", "min_payout", "max_payout", "min_len", "target_min", "target_max"):
                if k in data and data[k] not in ("", None):
                    d[k] = float(data[k])
            if "shorts_per_episode" in data and data["shorts_per_episode"]:
                d["shorts_per_episode"] = int(data["shorts_per_episode"])
            if "active" in data:
                d["active"] = bool(data["active"])
            if "hashtags" in data:
                d["hashtags"] = [h if h.startswith("#") else "#" + h
                                 for h in re.split(r"[,\s]+", (data["hashtags"] or "").strip()) if h]
            db.update_campaign(cid, d)
            return {"ok": True}
        m = re.fullmatch(r"/api/campaigns/(\d+)/scan", path)
        if m:
            cid = int(m.group(1))
            c = db.get_campaign(cid)
            if not c:
                raise ValueError("campaign not found")
            if not (c["data"].get("source_url") or c["data"].get("source_path")):
                raise ValueError("add the campaign's Dropbox link or a local file first")
            if db.has_job_for(f"campaign:{cid}"):
                raise ValueError("already scanning this campaign")
            if c["data"].get("last_error"):          # clear the old error when you kick off a new scan
                d = c["data"]; d["last_error"] = ""; db.update_campaign(cid, d)
            jid = db.add_job(f"campaign:{cid}", c["name"])
            control.jobs_wake.set()
            return {"ok": True, "job": jid}
        m = re.fullmatch(r"/api/shorts/(\d+)/publish", path)
        if m:                                            # you posted it: record url / views / audience
            cid = int(m.group(1))
            fields = {}
            if "published_url" in data:
                url = (data["published_url"] or "").strip()[:500]
                fields["published_url"] = url
                prev = db.get_clip(cid)
                if url and prev and not prev.get("published_url") and not prev.get("posted_at"):
                    fields["posted_at"] = time.time()      # start the 30-min submit window
            if "views" in data and data["views"] not in ("", None):
                fields["views"] = max(0, int(data["views"]))
            if "audience_pct" in data and data["audience_pct"] not in ("", None):
                fields["audience_pct"] = max(0.0, min(100.0, float(data["audience_pct"])))
            if "submitted" in data:
                fields["submitted"] = 1 if data["submitted"] else 0
            if fields:
                db.set_clip_fields(cid, **fields)
            return {"ok": True}
        if path == "/api/combine":
            ids = data.get("ids") or []
            if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
                raise ValueError("pick some shorts to combine")
            good = [i for i in ids if (c := db.get_clip(i)) and not c["file_deleted"]
                    and c["path"] and os.path.exists(c["path"])]
            if len(good) < 2:
                raise ValueError("pick at least 2 shorts that still have their video")
            if len(good) > 20:
                raise ValueError("that's a lot - keep it to 20 clips at a time")
            title = (data.get("title") or "").strip()[:95]
            jid = db.add_job("combine:" + ",".join(str(i) for i in good), title or "Compilation")
            control.log(f"📱 combine request #{jid} queued: {len(good)} shorts")
            control.jobs_wake.set()
            return {"ok": True, "job": jid, "count": len(good)}
        m = re.fullmatch(r"/api/jobs/(\d+)/cancel", path)
        if m:
            cur = db.c.execute("UPDATE jobs SET status='cancelled' WHERE id=? AND status='queued'", (int(m.group(1)),))
            db.c.commit()
            if not cur.rowcount:
                raise ValueError("already started - restart ClipBot to stop it, or reject the short after")
            control.log(f"📱 clip request #{m.group(1)} cancelled")
            return
        m = re.fullmatch(r"/api/shorts/(\d+)/problem", path)
        if m:
            from clipbot import sources
            cid = int(m.group(1))
            c = db.get_clip(cid)
            if not c:
                raise ValueError("that short is gone")
            problem = (data.get("problem") or "other").strip()[:40]
            note = (data.get("note") or "").strip()[:200]
            can_fix = bool(sources.url_from_video_key(c["video"])) and c["start"] is not None
            control.log(f"📱 problem on short #{cid}: {problem}" + (f" - \"{note}\"" if note else "")
                        + ("" if can_fix else " (can't auto-redo this one)"))
            if not can_fix:
                db.set_approval(cid, "problem")        # clear it out, but don't count as a taste reject
                return {"ok": True, "fixable": False}
            jid = db.add_job(f"refix:{cid}:{problem}", c["streamer"])
            control.jobs_wake.set()
            return {"ok": True, "fixable": True, "job": jid}
        m = re.fullmatch(r"/api/shorts/(\d+)/context", path)
        if m:
            from clipbot import sources
            c = db.get_clip(int(m.group(1)))
            side = data.get("side")
            if side not in ("before", "after"):
                raise ValueError("pick before or after")
            if not c:
                raise ValueError("that short is gone")
            if c["start"] is None or c["end"] is None:
                raise ValueError("can't grab context for this one - the original timing wasn't saved")
            url = sources.url_from_video_key(c["video"])
            if not url:
                raise ValueError("context clips only work for Twitch, Kick and YouTube shorts, not your own uploads")
            length = max(15.0, min(60.0, c["end"] - c["start"]))   # match the picked clip, within reason
            if side == "before":
                new_start = c["start"] - length
                new_end = c["start"] + 2                            # 2s overlap so a word isn't cut mid-sentence
            else:
                new_start = c["end"] - 2
                new_end = c["end"] + length
            new_start = max(0.0, new_start)
            if new_end - new_start < 5:
                raise ValueError("that moment is right at the start of the stream - no room before it")
            jid = db.add_job(url, c["streamer"], new_start, new_end)
            control.log(f"📱 context clip ({side} short #{c['id']}) queued: #{jid} [{new_start:.0f}s-{new_end:.0f}s]")
            control.jobs_wake.set()
            return {"ok": True, "job": jid}
        m = re.fullmatch(r"/api/shorts/(\d+)/card", path)
        if m:
            c = db.get_clip(int(m.group(1)))
            text = (data.get("text") or "").strip()
            if not text:
                raise ValueError("type your take first")
            if len(text) > 70:
                raise ValueError("keep it short - 70 characters max")
            if not c or c["file_deleted"] or not os.path.exists(c["path"] or ""):
                raise ValueError("that short's file is gone")
            if c["youtube_id"] or c["tiktok_id"]:
                raise ValueError("already posted - can't change it now")
            from clipbot import edit
            edit.add_text_card(c["path"], text, self.cfg["edit"])
            control.log(f"📱 added your take to short #{c['id']}: {text}")
            return
        m = re.fullmatch(r"/api/shorts/(\d+)/(approve|reject|title)", path)
        if m:
            cid, what = int(m.group(1)), m.group(2)
            if what == "title":
                t = (data.get("title") or "").strip()
                if not t:
                    raise ValueError("title can't be empty")
                db.set_title(cid, t)
            else:
                db.set_approval(cid, "approved" if what == "approve" else "rejected")
                if what == "approve":
                    self.add_hashtags(db, cid)       # pick reach hashtags now that it's going out
                control.log(f"📱 short #{cid} {what}d")
                control.jobs_wake.set()      # approved shorts upload right away, even mid-scan
            return
        if path == "/api/streamers":
            s = {k: (data.get(k) or "").strip() for k in ("name", "twitch", "kick", "youtube", "credit", "permission")}
            if not s["name"]:
                raise ValueError("name is required")
            if not s["permission"]:
                raise ValueError("write where they allowed clipping")
            if not (s["twitch"] or s["kick"] or s["youtube"]):
                raise ValueError("add a Twitch name, Kick name or YouTube link")
            s["twitch"] = s["twitch"].lstrip("@").rstrip("/").split("/")[-1]
            s["kick"] = s["kick"].lstrip("@").rstrip("/").split("/")[-1].split("?")[0]
            s["webcam"] = "auto"
            if not s["credit"]:
                s["credit"] = (f"https://twitch.tv/{s['twitch']}" if s["twitch"]
                               else f"https://kick.com/{s['kick']}" if s["kick"] else s["youtube"])
            db.save_streamer(s)
            control.log(f"📱 added streamer {s['name']}")
            return
        m = re.fullmatch(r"/api/streamers/(.+)/webcam", path)
        if m:
            from urllib.parse import unquote
            name = unquote(m.group(1))
            cams = json.loads(db.get_meta("webcam_overrides", "{}"))
            if data.get("mode") in ("auto", "none"):
                cams[name] = data["mode"]
            else:
                box = [float(v) for v in data.get("box") or []]
                if len(box) != 4 or not all(0 <= v <= 1 for v in box) or box[2] < 0.03 or box[3] < 0.03:
                    raise ValueError("drag a box around the camera first")
                cams[name] = [round(v, 4) for v in box]
                if data.get("lock"):
                    cams[name] = {"box": cams[name], "lock": True}
                folder = os.path.join(self.cfg["work_dir"], "frames")
                base = re.sub(r"[^A-Za-z0-9_-]", "_", name)
                try:
                    import shutil
                    from clipbot import edit
                    refs = edit.cam_refs_dir(self.cfg["work_dir"], name)
                    shutil.rmtree(refs, ignore_errors=True)          # new box = start learning fresh
                    os.makedirs(refs, exist_ok=True)
                    if not edit.save_cam_reference(os.path.join(folder, base + "_frame.jpg"), box,
                                                   os.path.join(refs, "you.png")):
                        raise RuntimeError("no picture loaded")
                except Exception as e:
                    control.log(f"  couldn't save camera picture ({e})")
            db.set_meta("webcam_overrides", json.dumps(cams))
            control.log(f"📱 camera spot for {name}: {cams[name]}")
            return
        m = re.fullmatch(r"/api/streamers/(.+)/(toggle|delete)", path)
        if m:
            from urllib.parse import unquote
            name, what = unquote(m.group(1)), m.group(2)
            if what == "delete":
                db.delete_streamer(name)
            else:
                off = set(json.loads(db.get_meta("disabled_streamers", "[]")))
                off.discard(name) if data.get("enabled") else off.add(name)
                db.set_meta("disabled_streamers", json.dumps(sorted(off)))
            return
        raise ValueError("unknown action")


def start(cfg, db_path):
    dc = cfg.get("dashboard") or {}
    if not dc.get("enabled", True):
        return None
    db = DB(db_path)
    password = str(dc.get("password") or "").strip() or db.get_meta("dashboard_password")
    if not password:
        password = "-".join(secrets.choice(["tiger", "rocket", "maple", "pixel", "ocean", "comet", "lemon",
                                            "storm", "violet", "cactus", "falcon", "ember"]) for _ in range(3))
        password += str(secrets.randbelow(90) + 10)
        db.set_meta("dashboard_password", password)
    salt = db.get_meta("cookie_salt") or secrets.token_hex(16)
    db.set_meta("cookie_salt", salt)
    Handler.cfg, Handler.db_path, Handler.password = cfg, db_path, password
    Handler.cookie_value = hashlib.sha256((salt + password).encode()).hexdigest()
    port = int(dc.get("port", 8765))
    class QuietServer(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            import sys
            if isinstance(sys.exc_info()[1], (ConnectionError, OSError)):
                return  # phone closed a video or lost signal - not a real problem
            super().handle_error(request, client_address)
    server = QuietServer(("0.0.0.0", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    control.log(f"🖥  Control panel on this PC: http://localhost:{port}   password: {password}")
    control.log(f"📱 From your phone (same Wi-Fi): http://{lan_ip()}:{port}")
    if dc.get("open_browser", True):
        import webbrowser
        threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    if dc.get("public_url"):
        control.log(f"   away from home: {dc['public_url']}")
    return server
