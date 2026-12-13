"""Automatic updates from your GitHub repo.

Checks the repo for a newer version, downloads it, makes sure the new code at least loads,
backs up the current version (to backup_previous/), installs it, and asks ClipBot to restart.
Never touches your settings, memory, videos or logins.
"""
import io
import json
import os
import py_compile
import shutil
import tempfile
import time
import zipfile

import requests

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION_FILE = os.path.join(HERE, "VERSION")
PROTECTED = {"config.yaml", "client_secret.json", "youtube_token.json", "tiktok_token.json",
             "start_windows.bat"}   # a running .bat breaks if overwritten
PROTECTED_DIRS = {"work", "my_videos", "backup_previous", ".git"}
RESTART_CODE = 3            # start_windows.bat restarts right away on this exit code


def current_version():
    try:
        with open(VERSION_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"sha": "", "date": "", "message": "installed by hand"}


def _api(url):
    r = requests.get(url, timeout=20, headers={"Accept": "application/vnd.github+json", "User-Agent": "ClipBot"})
    r.raise_for_status()
    return r.json()


def latest(repo, branch="main"):
    """Newest version on GitHub. Uses git's own address (not the rate-limited API) to get the
    version id, and the public commits feed for its description."""
    import re
    r = requests.get(f"https://github.com/{repo}.git/info/refs?service=git-upload-pack", timeout=20,
                     headers={"User-Agent": "git/2.40 ClipBot"})
    r.raise_for_status()
    m = re.search(rb"([0-9a-f]{40}) refs/heads/" + re.escape(branch.encode()) + rb"\b", r.content)
    if not m:
        raise RuntimeError(f"branch '{branch}' not found in {repo}")
    sha = m.group(1).decode()
    message, date = "new version", ""
    try:
        feed = requests.get(f"https://github.com/{repo}/commits/{branch}.atom", timeout=20,
                            headers={"User-Agent": "ClipBot"}).text
        # find the entry for this exact version (the feed can lag a few minutes behind)
        entry = ""
        for e in feed.split("<entry>")[1:]:
            if sha in e:
                entry = e
                break
        t = re.search(r"<title>\s*(.*?)\s*</title>", entry, re.S)
        d = re.search(r"<updated>(.*?)</updated>", entry)
        if t:
            import html
            message = html.unescape(t.group(1)).splitlines()[0][:120]
        if d:
            date = d.group(1)
    except Exception:
        pass
    return {"sha": sha, "date": date, "message": message}


def check(cfg):
    """Returns (new_version_or_None, message)."""
    au = cfg.get("auto_update") or {}
    repo = (au.get("repo") or "").strip()
    if not au.get("enabled", True) or not repo:
        return None, "auto-update is off (set auto_update: repo in config.yaml)"
    new = latest(repo, au.get("branch", "main"))
    if new["sha"] == current_version().get("sha"):
        return None, "up to date"
    return new, f"new version: {new['message']}"


def _protected(rel):
    parts = rel.replace("\\", "/").split("/")
    return parts[0] in PROTECTED_DIRS or rel.replace("\\", "/") in PROTECTED


def install(cfg, new):
    """Download, verify, back up, install. Returns True if ClipBot should restart."""
    au = cfg.get("auto_update") or {}
    repo, branch = au["repo"], au.get("branch", "main")
    r = requests.get(f"https://codeload.github.com/{repo}/zip/{new['sha']}", timeout=120,
                     headers={"User-Agent": "ClipBot"})
    r.raise_for_status()
    with tempfile.TemporaryDirectory() as tmp:
        zipfile.ZipFile(io.BytesIO(r.content)).extractall(tmp)
        roots = [os.path.join(tmp, d) for d in os.listdir(tmp)]
        src = roots[0] if len(roots) == 1 and os.path.isdir(roots[0]) else tmp
        if not os.path.exists(os.path.join(src, "main.py")):
            raise RuntimeError("that repo doesn't look like ClipBot (no main.py)")
        # 1) make sure every Python file in the new version at least compiles
        for dirpath, _, files in os.walk(src):
            for f in files:
                if f.endswith(".py"):
                    py_compile.compile(os.path.join(dirpath, f), doraise=True,
                                       cfile=os.path.join(tmp, "check.pyc"))
        # 2) back up the current program files
        backup = os.path.join(HERE, "backup_previous")
        shutil.rmtree(backup, ignore_errors=True)
        for dirpath, dirs, files in os.walk(HERE):
            rel_dir = os.path.relpath(dirpath, HERE)
            if rel_dir != "." and _protected(rel_dir):
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for f in files:
                rel = os.path.normpath(os.path.join(rel_dir, f))
                if _protected(rel) or f.endswith((".pyc", ".log")):
                    continue
                os.makedirs(os.path.join(backup, os.path.dirname(rel)), exist_ok=True)
                shutil.copy2(os.path.join(HERE, rel), os.path.join(backup, rel))
        # 3) copy the new files in (never settings/memory/videos/logins)
        for dirpath, dirs, files in os.walk(src):
            rel_dir = os.path.relpath(dirpath, src)
            if rel_dir != "." and _protected(rel_dir):
                dirs[:] = []
                continue
            for f in files:
                rel = os.path.normpath(os.path.join(rel_dir, f))
                if _protected(rel) or f == "check.pyc":
                    continue
                dest = os.path.join(HERE, rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copy2(os.path.join(src, rel), dest)
    with open(VERSION_FILE, "w", encoding="utf-8") as f:
        json.dump(dict(new, installed=time.strftime("%Y-%m-%d %H:%M")), f)
    return True
