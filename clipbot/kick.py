"""Kick support: list a channel's past streams (VODs) and its most-viewed clips.

Uses Kick's public website API. Kick sometimes blocks automated access; if it does,
ClipBot says so and moves on. Setting kick.cookies_from_browser in config.yaml lets
ClipBot use your own logged-in browser session (Firefox works best on Windows).
"""
import requests

BASE = "https://kick.com/api/v2/channels"


class KickBlocked(RuntimeError):
    pass


def load_browser_cookies(browser):
    """Your browser's kick.com cookies (empty if not set or unreadable)."""
    if not browser:
        return []
    try:
        from yt_dlp.cookies import extract_cookies_from_browser
        jar = extract_cookies_from_browser(browser.lower())
        return [c for c in jar if "kick.com" in (c.domain or "")]
    except Exception as e:
        print(f"    couldn't read {browser} cookies ({str(e)[:80]}). Firefox usually works best on Windows.")
        return []


class Kick:
    def __init__(self, cookies_from_browser=""):
        self.s = requests.Session()
        self.s.headers.update({
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ClipBot/1.0",
        })
        for c in load_browser_cookies(cookies_from_browser):
            self.s.cookies.set(c.name, c.value, domain=c.domain, path=c.path)

    def _get(self, url, **params):
        try:
            r = self.s.get(url, params=params, timeout=30)
        except requests.RequestException as e:
            raise KickBlocked(f"couldn't reach Kick ({e.__class__.__name__})")
        ctype = r.headers.get("content-type", "")
        if r.status_code in (401, 403, 429) or ("json" not in ctype and r.status_code == 200):
            raise KickBlocked(f"Kick blocked the request (HTTP {r.status_code})")
        if r.status_code == 404:
            raise KickBlocked("Kick channel not found - check the username")
        r.raise_for_status()
        return r.json()

    def vods(self, slug, limit):
        data = self._get(f"{BASE}/{slug}/videos")
        items = data if isinstance(data, list) else (data.get("data") or data.get("videos") or [])
        out = []
        for v in items[: max(limit, 1)]:
            vid = v.get("video") or {}
            uuid = vid.get("uuid") or v.get("uuid")
            if not uuid:
                continue
            out.append({
                "id": f"kickvod:{uuid}",
                "url": f"https://kick.com/video/{uuid}",
                "title": v.get("session_title") or vid.get("title") or "",
                "video": f"kick:{uuid}",
                "live": bool(v.get("is_live")),
            })
        return out

    def top_clips(self, slug, n):
        data = self._get(f"{BASE}/{slug}/clips", sort="view", time="day")
        items = data.get("clips") if isinstance(data, dict) else data
        out = []
        for c in (items or [])[:20]:
            cid = c.get("id")
            if not cid:
                continue
            out.append({
                "id": str(cid),
                "url": f"https://kick.com/{slug}?clip={cid}",
                "direct_url": c.get("clip_url") or c.get("video_url"),
                "title": c.get("title") or "",
                "view_count": int(c.get("views") or c.get("view_count") or 0),
            })
        return sorted(out, key=lambda c: c["view_count"], reverse=True)[:n]
