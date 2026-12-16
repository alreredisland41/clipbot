"""ClipBot's permanent memory: a small SQLite file (work/clipbot.db).

It remembers every VOD and clip it has looked at, the exact stretch of each video
it has already used, and a fingerprint of what was said in every short it made.
The memory stays even after the video files are deleted, so storage stays small.
"""
import json
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(
    id TEXT PRIMARY KEY, streamer TEXT, done_at REAL,
    tries INTEGER DEFAULT 0, status TEXT DEFAULT 'done');
CREATE TABLE IF NOT EXISTS clips(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    streamer TEXT, source_id TEXT, path TEXT,
    title TEXT, description TEXT, tags TEXT, created_at REAL,
    youtube_id TEXT, youtube_at REAL, youtube_tries INTEGER DEFAULT 0,
    tiktok_id TEXT, tiktok_at REAL, tiktok_tries INTEGER DEFAULT 0,
    fingerprint TEXT, video TEXT, start REAL, end REAL, file_deleted INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS moments(
    video TEXT, start REAL, end REAL, streamer TEXT, at REAL);
CREATE INDEX IF NOT EXISTS moments_video ON moments(video);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS jobs(
    id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT, streamer TEXT, start REAL, end REAL,
    status TEXT DEFAULT 'queued', error TEXT, created REAL);
CREATE TABLE IF NOT EXISTS extra_streamers(name TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS campaigns(
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, data TEXT, created_at REAL);
"""

# Columns added after the first version, so an older clipbot.db upgrades itself.
MIGRATIONS = [
    ("sources", "tries", "INTEGER DEFAULT 0"),
    ("sources", "status", "TEXT DEFAULT 'done'"),
    ("clips", "fingerprint", "TEXT"),
    ("clips", "video", "TEXT"),
    ("clips", "start", "REAL"),
    ("clips", "end", "REAL"),
    ("clips", "file_deleted", "INTEGER DEFAULT 0"),
    ("clips", "approval", "TEXT DEFAULT 'auto'"),   # auto | approved | rejected
    ("clips", "score", "REAL DEFAULT 0"),            # how good the moment looked (higher = better)
    ("clips", "kind", "TEXT DEFAULT ''"),            # what stood out: hype/jumpscare/scream/laughing/chat
    ("clips", "campaign_id", "INTEGER"),             # paid campaign this clip belongs to (NULL = normal streamer clip)
    ("clips", "published_url", "TEXT"),              # where you posted it (you paste this in)
    ("clips", "views", "INTEGER DEFAULT 0"),         # views you entered, for earnings tracking
    ("clips", "submitted", "INTEGER DEFAULT 0"),     # you marked it submitted to the campaign
    ("clips", "audience_pct", "REAL"),               # % of audience from US/UK/CA/AU (from your analytics)
    ("clips", "warn", "TEXT DEFAULT ''"),            # compliance flag to eyeball before posting
    ("clips", "posted_at", "REAL"),                  # when you posted it (starts the 30-min submit window)
    ("jobs", "count", "INTEGER DEFAULT 0"),          # own videos: how many shorts to find
    ("jobs", "started_at", "REAL"),                  # when a job went to 'working' (to spot stuck ones)
]

PLATFORMS = ("youtube", "tiktok")


class DB:
    def __init__(self, path):
        self.path = path
        self.c = sqlite3.connect(path, timeout=30, check_same_thread=False)
        self.c.row_factory = sqlite3.Row
        self.c.executescript(SCHEMA)
        for table, col, kind in MIGRATIONS:
            cols = {r["name"] for r in self.c.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                self.c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
        self.c.commit()

    # ---- sources (VODs and Twitch clips already looked at) ----
    def seen(self, source_id, max_tries=3):
        r = self.c.execute("SELECT status, tries FROM sources WHERE id=?", (source_id,)).fetchone()
        return r is not None and (r["status"] == "done" or r["tries"] >= max_tries)

    def mark(self, source_id, streamer):
        self.c.execute("INSERT INTO sources(id,streamer,done_at,status) VALUES(?,?,?,'done') "
                       "ON CONFLICT(id) DO UPDATE SET status='done', done_at=excluded.done_at",
                       (source_id, streamer, time.time()))
        self.c.commit()

    def mark_failed(self, source_id, streamer):
        self.c.execute("INSERT INTO sources(id,streamer,done_at,tries,status) VALUES(?,?,?,1,'failed') "
                       "ON CONFLICT(id) DO UPDATE SET tries=tries+1, done_at=excluded.done_at",
                       (source_id, streamer, time.time()))
        self.c.commit()

    # ---- moments (stretches of a video already used) ----
    def overlaps(self, video, start, end, min_overlap=0.3):
        """True if [start, end] mostly overlaps a stretch of this video we already used."""
        if not video or start is None:
            return False
        for r in self.c.execute("SELECT start, end FROM moments WHERE video=? AND start<? AND end>?",
                                (video, end, start)):
            shared = min(end, r["end"]) - max(start, r["start"])
            shortest = max(1.0, min(end - start, r["end"] - r["start"]))
            if shared / shortest >= min_overlap:
                return True
        return False

    def add_moment(self, video, start, end, streamer):
        if video and start is not None:
            self.c.execute("INSERT INTO moments VALUES(?,?,?,?,?)", (video, start, end, streamer, time.time()))
            self.c.commit()

    # ---- clips ----
    def add_clip(self, streamer, source_id, path, title, description, tags,
                 fingerprint="", video=None, start=None, end=None, score=0.0, kind=""):
        self.c.execute(
            "INSERT INTO clips(streamer,source_id,path,title,description,tags,created_at,"
            "fingerprint,video,start,end,score,kind) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (streamer, source_id, path, title, description, ",".join(tags), time.time(),
             fingerprint, video, start, end, score, kind))
        self.c.commit()

    def decisions_by_kind(self):
        """How many clips of each kind you've approved vs rejected. Feeds the learning."""
        rows = self.c.execute(
            "SELECT kind, approval, COUNT(*) n FROM clips "
            "WHERE approval IN ('approved','rejected') AND kind<>'' GROUP BY kind, approval").fetchall()
        out = {}
        for r in rows:
            out.setdefault(r["kind"], {"approved": 0, "rejected": 0})[r["approval"]] = r["n"]
        return out

    def fingerprints(self, streamer, limit=3000):
        return self.c.execute(
            "SELECT id, title, fingerprint FROM clips WHERE streamer=? AND fingerprint<>'' "
            "ORDER BY created_at DESC LIMIT ?", (streamer, limit)).fetchall()

    def pending(self, platform, require_approval=False):
        assert platform in PLATFORMS
        ok = "approval='approved'" if require_approval else "approval<>'rejected'"
        # campaign clips are posted by hand, so they never enter the auto-upload queue
        return self.c.execute(
            f"SELECT * FROM clips WHERE {platform}_id IS NULL AND {platform}_tries < 3 "
            f"AND file_deleted=0 AND campaign_id IS NULL AND {ok} ORDER BY created_at").fetchall()

    # ---- paid campaigns ----
    def campaigns(self):
        return [dict(r, data=json.loads(r["data"])) for r in
                self.c.execute("SELECT * FROM campaigns ORDER BY id").fetchall()]

    def get_campaign(self, cid):
        r = self.c.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
        return dict(r, data=json.loads(r["data"])) if r else None

    def add_campaign(self, name, data):
        cur = self.c.execute("INSERT INTO campaigns(name,data,created_at) VALUES(?,?,?)",
                             (name, json.dumps(data), time.time()))
        self.c.commit()
        return cur.lastrowid

    def update_campaign(self, cid, data):
        self.c.execute("UPDATE campaigns SET data=? WHERE id=?", (json.dumps(data), cid))
        self.c.commit()

    def campaign_clips(self, cid):
        return [dict(r) for r in self.c.execute(
            "SELECT * FROM clips WHERE campaign_id=? ORDER BY created_at DESC", (cid,)).fetchall()]

    def fingerprint_in_other_campaign(self, fp, cid, thresh=0.5):
        """Has this same moment already been used for a DIFFERENT campaign? (don't double-submit)"""
        if not fp:
            return False
        import clipbot.dedup as dedup
        for r in self.c.execute(
                "SELECT fingerprint FROM clips WHERE campaign_id IS NOT NULL AND campaign_id<>? "
                "AND fingerprint IS NOT NULL AND fingerprint<>''", (cid,)).fetchall():
            if dedup.similarity(fp, r["fingerprint"]) >= thresh:
                return True
        return False

    def set_clip_fields(self, clip_id, **fields):
        cols = ", ".join(f"{k}=?" for k in fields)
        self.c.execute(f"UPDATE clips SET {cols} WHERE id=?", (*fields.values(), clip_id))
        self.c.commit()

    def uploaded(self, clip_id, platform, remote_id):
        self.c.execute(f"UPDATE clips SET {platform}_id=?, {platform}_at=? WHERE id=?",
                       (remote_id, time.time(), clip_id))
        self.c.commit()

    def failed(self, clip_id, platform):
        self.c.execute(f"UPDATE clips SET {platform}_tries={platform}_tries+1 WHERE id=?", (clip_id,))
        self.c.commit()

    def last_posted_by_streamer(self, platform):
        return {r[0]: r[1] for r in self.c.execute(
            f"SELECT streamer, MAX({platform}_at) FROM clips WHERE {platform}_at IS NOT NULL GROUP BY streamer")}

    def last_upload_at(self, platform):
        r = self.c.execute(f"SELECT MAX({platform}_at) FROM clips").fetchone()[0]
        return r or 0

    def uploads_last_day(self, platform):
        return self.c.execute(f"SELECT COUNT(*) FROM clips WHERE {platform}_at > ?",
                              (time.time() - 86400,)).fetchone()[0]

    # ---- storage cleanup ----
    def finished(self, platforms):
        """Clips whose video file is still on disk and that every enabled platform has."""
        if not platforms:
            return []
        done = " AND ".join(f"{p}_id IS NOT NULL" for p in platforms)
        return self.c.execute(f"SELECT * FROM clips WHERE file_deleted=0 AND {done}").fetchall()

    def rejected_with_files(self):
        # 'problem' = you reported an issue and it's being redone; clean its file up like a reject,
        # but note it's counted separately so it never skews what ClipBot learns about your taste.
        return self.c.execute(
            "SELECT * FROM clips WHERE file_deleted=0 AND approval IN ('rejected','problem')").fetchall()

    def waiting_count(self):
        """Streamer shorts made but not uploaded anywhere yet (and not rejected).
        Campaign clips are posted by hand, so they don't count toward the scan pause."""
        return self.c.execute("SELECT COUNT(*) FROM clips WHERE file_deleted=0 AND approval<>'rejected' "
                              "AND youtube_id IS NULL AND tiktok_id IS NULL AND campaign_id IS NULL").fetchone()[0]

    def stale(self, days):
        return self.c.execute("SELECT * FROM clips WHERE file_deleted=0 AND created_at < ?",
                              (time.time() - days * 86400,)).fetchall()

    def file_gone(self, clip_id):
        self.c.execute("UPDATE clips SET file_deleted=1 WHERE id=?", (clip_id,))
        self.c.commit()

    # ---- phone controls ----
    def get_meta(self, key, default=None):
        r = self.c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def set_meta(self, key, value):
        self.c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, str(value)))
        self.c.commit()

    def recent_clips(self, limit=60):
        return [dict(r) for r in self.c.execute(
            "SELECT * FROM clips ORDER BY created_at DESC LIMIT ?", (limit,))]

    def get_clip(self, clip_id):
        r = self.c.execute("SELECT * FROM clips WHERE id=?", (clip_id,)).fetchone()
        return dict(r) if r else None

    def set_approval(self, clip_id, value):
        self.c.execute("UPDATE clips SET approval=? WHERE id=?", (value, clip_id))
        self.c.commit()

    def set_title(self, clip_id, title):
        self.c.execute("UPDATE clips SET title=? WHERE id=?", (title[:95], clip_id))
        self.c.commit()

    def add_job(self, url, streamer, start=None, end=None, count=0):
        cur = self.c.execute("INSERT INTO jobs(url,streamer,start,end,created,count) VALUES(?,?,?,?,?,?)",
                             (url, streamer, start, end, time.time(), count))
        self.c.commit()
        return cur.lastrowid

    def next_job(self):
        # campaign scans (the paid ones) jump the queue; then oldest first
        r = self.c.execute(
            "SELECT * FROM jobs WHERE status='queued' "
            "ORDER BY (url LIKE 'campaign:%') DESC, id LIMIT 1").fetchone()
        return dict(r) if r else None

    def campaign_job_active(self):
        """Is a paid-campaign scan queued or running right now? (used to hold streamer scans back)"""
        return self.c.execute(
            "SELECT COUNT(*) FROM jobs WHERE url LIKE 'campaign:%' "
            "AND status IN ('queued','working')").fetchone()[0] > 0

    def set_job(self, job_id, status, error=None):
        if status == "working":
            self.c.execute("UPDATE jobs SET status=?, error=?, started_at=? WHERE id=?",
                           (status, error, time.time(), job_id))
        else:
            self.c.execute("UPDATE jobs SET status=?, error=? WHERE id=?", (status, error, job_id))
        self.c.commit()

    def abandon_stuck_jobs(self):
        """On startup, nothing is really running, so any job still marked 'working' is a leftover
        from a crash or a kill. Abandon it so it never blocks updates again. Returns how many."""
        cur = self.c.execute(
            "UPDATE jobs SET status='failed', error='interrupted - abandoned on restart' WHERE status='working'")
        self.c.commit()
        return cur.rowcount

    def working_jobs_age(self):
        """Seconds the oldest 'working' job has been running (None if none). NULL started_at reads as very old."""
        r = self.c.execute("SELECT MIN(COALESCE(started_at, 0)) m, COUNT(*) n "
                           "FROM jobs WHERE status='working'").fetchone()
        if not r or not r["n"]:
            return None
        return time.time() - (r["m"] or 0)

    def has_job_for(self, url):
        # only an active job blocks a re-run; a finished or failed one shouldn't
        return self.c.execute(
            "SELECT 1 FROM jobs WHERE url=? AND status IN ('queued','working')",
            (url,)).fetchone() is not None

    def recent_jobs(self, limit=15):
        return [dict(r) for r in self.c.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]

    def extra_streamers(self):
        return [json.loads(r["data"]) for r in self.c.execute("SELECT data FROM extra_streamers ORDER BY name")]

    def save_streamer(self, s):
        self.c.execute("INSERT OR REPLACE INTO extra_streamers VALUES(?,?)", (s["name"], json.dumps(s)))
        self.c.commit()

    def delete_streamer(self, name):
        self.c.execute("DELETE FROM extra_streamers WHERE name=?", (name,))
        self.c.commit()

    # ---- backups ----
    def backup_if_due(self, folder, keep=7, every_hours=24):
        r = self.c.execute("SELECT value FROM meta WHERE key='last_backup'").fetchone()
        if r and time.time() - float(r["value"]) < every_hours * 3600:
            return None
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, time.strftime("clipbot-%Y-%m-%d_%H%M.db"))
        with sqlite3.connect(dest) as out:
            self.c.backup(out)
        self.c.execute("INSERT OR REPLACE INTO meta VALUES('last_backup', ?)", (str(time.time()),))
        self.c.commit()
        old = sorted(f for f in os.listdir(folder) if f.startswith("clipbot-") and f.endswith(".db"))
        for f in old[:-keep]:
            os.remove(os.path.join(folder, f))
        return dest

    def stats(self):
        q = lambda sql: self.c.execute(sql).fetchone()[0]
        return {
            "videos/clips checked": q("SELECT COUNT(*) FROM sources WHERE status='done'"),
            "failed (will retry)": q("SELECT COUNT(*) FROM sources WHERE status='failed' AND tries<3"),
            "moments remembered": q("SELECT COUNT(*) FROM moments"),
            "shorts made": q("SELECT COUNT(*) FROM clips"),
            "on YouTube": q("SELECT COUNT(*) FROM clips WHERE youtube_id IS NOT NULL"),
            "on TikTok": q("SELECT COUNT(*) FROM clips WHERE tiktok_id IS NOT NULL"),
            "video files still on disk": q("SELECT COUNT(*) FROM clips WHERE file_deleted=0"),
        }
