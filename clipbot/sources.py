"""Finding and downloading footage (yt-dlp + Twitch API)."""
import datetime as dt
import glob
import os

import requests
import yt_dlp
from yt_dlp.utils import download_range_func


KICK_COOKIES_BROWSER = ""      # set from config: lets yt-dlp use your browser login for kick.com


def _opts(url, opts):
    if KICK_COOKIES_BROWSER and "kick.com" in (url or ""):
        opts["cookiesfrombrowser"] = (KICK_COOKIES_BROWSER.lower(),)
    return opts


def _find(base):
    files = [f for f in glob.glob(glob.escape(base) + ".*") if not f.endswith((".part", ".ytdl"))]
    if not files:
        raise RuntimeError(f"download produced no file for {base}")
    return max(files, key=os.path.getsize)


def list_recent_vods(url, limit):
    opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist",
            "playlistend": limit, "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(url, download=False)
    out = []
    for e in (info.get("entries") or [])[:limit]:
        if not e or not e.get("id"):
            continue
        u = e.get("url") or e.get("webpage_url")
        if not u or not u.startswith("http"):
            u = f"https://www.youtube.com/watch?v={e['id']}"
        live = e.get("is_live") or e.get("live_status") in ("is_live", "is_upcoming", "post_live")
        out.append({"id": f"vod:{e['id']}", "url": u, "title": e.get("title") or "",
                    "video": video_key(u, e["id"]), "live": bool(live)})
    return out


def video_key(url, vid):
    """One name per video, shared by VOD scans and Twitch clips taken from that VOD."""
    vid = str(vid)
    if "twitch.tv" in url:
        return "twitch:" + vid.lstrip("v")
    return "yt:" + vid


def _run(url, opts):
    """Download; if the stream's format confuses the normal downloader, retry through FFmpeg."""
    opts = dict(opts, concurrent_fragment_downloads=8)          # grab 8 pieces at once
    try:
        with yt_dlp.YoutubeDL(_opts(url, opts)) as y:
            y.download([url])
    except yt_dlp.utils.DownloadError as e:
        if "fragment" not in str(e).lower() and "hls" not in str(e).lower():
            raise
        print("    unusual stream format - retrying with FFmpeg")
        opts.pop("concurrent_fragment_downloads", None)
        opts["hls_prefer_native"] = False
        with yt_dlp.YoutubeDL(_opts(url, opts)) as y:
            y.download([url])


def download_audio(url, base):
    opts = {"quiet": True, "no_warnings": True, "format": "bestaudio/audio_only/worst",
            "outtmpl": base + ".%(ext)s"}
    _run(url, opts)
    return _find(base)


def is_direct_file_url(url):
    """A link we can just download with plain HTTP (a real file), vs. a page yt-dlp must extract."""
    low = (url or "").lower().split("?")[0]
    return low.endswith(VIDEO_EXTS) or "dropbox.com" in (url or "")


def download_full_video(url, dest):
    """Download a whole video from YouTube/Twitch/etc. to dest, using yt-dlp (handles the pages
    a plain download can't). For campaign footage that lives on a streaming site.

    YouTube often 403s the default download, so we try a few of its player clients - the
    android/ios/tv ones usually get through - and a progressive (single-file) format first."""
    base = os.path.splitext(dest)[0]
    is_yt = any(h in (url or "") for h in ("youtube.com", "youtu.be"))
    attempts = [["android"], ["ios"], ["tv"], ["web"]] if is_yt else [None]
    last = None
    for client in attempts:
        for f in glob.glob(glob.escape(base) + ".*"):     # clear partials from a failed attempt
            try:
                os.remove(f)
            except OSError:
                pass
        opts = {"quiet": True, "no_warnings": True,
                "format": "best[ext=mp4]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best",
                "merge_output_format": "mp4", "outtmpl": base + ".%(ext)s",
                "retries": 5, "fragment_retries": 5}
        if client:
            opts["extractor_args"] = {"youtube": {"player_client": client}}
        try:
            _run(url, opts)
            f = _find(base)
            if f != dest:
                os.replace(f, dest)
            return dest
        except Exception as e:
            last = e
            if client:
                print(f"    youtube {client[0]} client didn't work, trying another")
            continue
    raise last


VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".ts")


def is_local(url):
    return bool(url) and not str(url).lower().startswith(("http://", "https://")) and os.path.isfile(url)


def local_key(path):
    import hashlib
    st = os.stat(path)
    return hashlib.sha1(f"{os.path.basename(path)}|{st.st_size}".encode()).hexdigest()[:16]


def cut_local(path, base, start=None, end=None):
    """Cut a piece out of your own video file (re-encoded so the cut is exact)."""
    import subprocess
    out = base + ".mp4"
    cmd = ["ffmpeg", "-y", "-v", "error"]
    if start is not None:
        cmd += ["-ss", f"{max(0.0, start):.2f}"]
    cmd += ["-i", path]
    if start is not None and end is not None:
        cmd += ["-t", f"{max(0.5, end - start):.2f}"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out]
    subprocess.run(cmd, check=True)
    return out


def download_video(url, base, start=None, end=None):
    if is_local(url):
        return cut_local(url, base, start, end)
    opts = {"quiet": True, "no_warnings": True,
            "format": "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
            "merge_output_format": "mp4", "outtmpl": base + ".%(ext)s"}
    if start is not None:
        opts["download_ranges"] = download_range_func(None, [(start, end)])
        opts["force_keyframes_at_cuts"] = True
    _run(url, opts)
    return _find(base)


class TwitchAPI:
    def __init__(self, client_id, client_secret):
        self.cid, self.secret, self._tok = client_id, client_secret, None

    def _token(self):
        if not self._tok:
            r = requests.post("https://id.twitch.tv/oauth2/token", params={
                "client_id": self.cid, "client_secret": self.secret,
                "grant_type": "client_credentials"}, timeout=30)
            r.raise_for_status()
            self._tok = r.json()["access_token"]
        return self._tok

    def get(self, path, **params):
        r = requests.get(f"https://api.twitch.tv/helix/{path}", params=params, timeout=30,
                         headers={"Client-ID": self.cid, "Authorization": f"Bearer {self._token()}"})
        r.raise_for_status()
        return r.json()["data"]

    def top_clips(self, login, hours, n):
        users = self.get("users", login=login)
        if not users:
            return []
        since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        clips = self.get("clips", broadcaster_id=users[0]["id"], started_at=since, first=20)
        return sorted(clips, key=lambda c: c["view_count"], reverse=True)[:n]


def video_length(url):
    """Length in seconds of a link or file (None if unknown)."""
    if is_local(url):
        import subprocess
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                              "default=nw=1:nk=1", url], capture_output=True, text=True).stdout.strip()
        return float(out or 0) or None
    with yt_dlp.YoutubeDL(_opts(url, {"quiet": True, "no_warnings": True, "skip_download": True})) as y:
        return (y.extract_info(url, download=False) or {}).get("duration")


def video_key_for(url):
    """Video key for a pasted link, so phone requests share memory with automatic scans."""
    import re
    m = re.search(r"kick\.com/video/([0-9a-fA-F-]{36})", url)
    if m:
        return "kick:" + m.group(1)
    m = re.search(r"twitch\.tv/videos/(\d+)", url)
    if m:
        return "twitch:" + m.group(1)
    m = re.search(r"(?:youtube\.com/(?:watch\?v=|live/|shorts/)|youtu\.be/)([\w-]{11})", url)
    if m:
        return "yt:" + m.group(1)
    return None


def fetch_to_file(url, dest):
    """Download a direct video link (e.g. a campaign's Dropbox file) to dest. Runs on your PC,
    where the network is open. Turns a Dropbox share link into a direct download."""
    import re
    u = url.strip()
    if "dropbox.com" in u:                       # force a direct download, keep the host as-is
        u = re.sub(r"[?&]dl=0", "", u)           # (swapping the host breaks newer /scl/fi/ links)
        u = re.sub(r"[?&]dl=1", "", u)
        u = u + ("&" if "?" in u else "?") + "dl=1"
    headers = {"User-Agent": "Mozilla/5.0"}
    with requests.get(u, stream=True, timeout=180, headers=headers, allow_redirects=True) as r:
        r.raise_for_status()
        ctype = r.headers.get("Content-Type", "").lower()
        if "text/html" in ctype:                 # got a web page, not the file
            raise ValueError("that link opened a web page, not a video file - use a direct link to the "
                             "MP4 (Dropbox: 'Copy link', make sure it's shareable), not a folder or preview page")
        tmp = dest + ".part"
        got = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 20):
                if chunk:
                    f.write(chunk)
                    got += len(chunk)
        if got < 100_000:                        # way too small to be an episode - almost certainly an error page
            os.remove(tmp)
            raise ValueError("the download was empty or tiny - check the link is public and points right at the video")
        os.replace(tmp, dest)
    return dest


def url_from_video_key(video):
    """Rebuild a downloadable link from the key stored on a clip (twitch:/kick:/yt:).
    Returns None for keys we can't turn back into a link (e.g. your own uploaded files)."""
    if not video or ":" not in str(video):
        return None
    kind, _, vid = str(video).partition(":")
    if kind == "twitch":
        return f"https://www.twitch.tv/videos/{vid}"
    if kind == "kick":
        return f"https://kick.com/video/{vid}"
    if kind == "yt":
        return f"https://www.youtube.com/watch?v={vid}"
    return None


def youtube_feeds(url, include_videos=False):
    """A YouTube channel link -> its past-streams page (and regular videos page if wanted)."""
    import re
    url = url.strip().rstrip("/")
    m = re.match(r"(https?://(?:www\.|m\.)?youtube\.com/(?:@[^/?#]+|channel/[^/?#]+|c/[^/?#]+|user/[^/?#]+))(/[^?#]*)?", url)
    if not m:
        return [url]                      # a playlist or other link: use as-is
    base, tab = m.group(1), (m.group(2) or "")
    feeds = []
    if tab in ("", "/streams", "/live", "/featured"):
        feeds.append(base + "/streams")
    if tab == "/videos" or include_videos:
        feeds.append(base + "/videos")
    return feeds or [url]


def latest_frame(streamer, out_path, random_spot=False):
    """Save a real full-size frame from the streamer's latest finished stream.
    Falls back to the stream's thumbnail if grabbing a frame fails."""
    try:
        return _real_frame(streamer, out_path, random_spot)
    except Exception as e:
        print(f"    couldn't grab a real frame ({str(e)[:80]}) - using the stream thumbnail")
    return _thumb_frame(streamer, out_path)


def _local_frame(streamer, out_path, random_spot=False):
    import random
    import subprocess
    path = streamer.get("last_file")
    if not path or not os.path.isfile(path):
        raise RuntimeError("upload a video first")
    length = video_length(path) or 10
    at = random.uniform(0.1, 0.9) * length if random_spot else length * 0.3
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{at:.2f}", "-i", path, "-frames:v", "1",
                    "-q:v", "2", out_path], check=True)
    return out_path


def _real_frame(streamer, out_path, random_spot=False):
    if streamer.get("local"):
        return _local_frame(streamer, out_path, random_spot)
    import random
    import subprocess
    import tempfile
    vods = []
    if streamer.get("twitch"):
        vods += list_recent_vods(f"https://www.twitch.tv/{streamer['twitch']}/videos?filter=archives&sort=time", 3)
    if streamer.get("kick"):
        from clipbot.kick import Kick
        vods += Kick().vods(streamer["kick"], 3)
    if streamer.get("youtube"):
        for feed in youtube_feeds(streamer["youtube"]):
            vods += list_recent_vods(feed, 2)
    vods = [v for v in vods if not v.get("live")]
    if not vods:
        raise RuntimeError("no finished streams found")
    spots = [random.randint(300, 5400)] if random_spot else [900, 300, 60]
    last = None
    for v in vods[:2]:
        for at in spots:
            with tempfile.TemporaryDirectory() as tmp:
                try:
                    vid = download_video(v["url"], os.path.join(tmp, "f"), at, at + 3)
                    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "1", "-i", vid, "-frames:v", "1",
                                    "-q:v", "2", out_path], check=True)
                    return out_path
                except Exception as e:
                    last = e
    raise RuntimeError(str(last))


def _thumb_frame(streamer, out_path):
    feeds = []
    if streamer.get("twitch"):
        feeds.append(f"https://www.twitch.tv/{streamer['twitch']}/videos?filter=archives&sort=time")
    if streamer.get("kick"):
        feeds.append(f"https://kick.com/{streamer['kick']}/videos")
    if streamer.get("youtube"):
        feeds += youtube_feeds(streamer["youtube"])
    last_err = None
    for feed in feeds:
        try:
            if "kick.com" in feed:
                from clipbot.kick import Kick
                vods = Kick().vods(streamer["kick"], 1)
            else:
                vods = list_recent_vods(feed, 2)
            for v in vods:
                with yt_dlp.YoutubeDL(_opts(v["url"], {"quiet": True, "no_warnings": True,
                                                       "skip_download": True})) as y:
                    info = y.extract_info(v["url"], download=False) or {}
                thumbs = [t for t in (info.get("thumbnails") or []) if t.get("url")]
                if not thumbs and info.get("thumbnail"):
                    thumbs = [{"url": info["thumbnail"]}]
                if not thumbs:
                    continue
                best = max(thumbs, key=lambda t: (t.get("width") or 0) * (t.get("height") or 0) or t.get("preference") or 0)
                url = best["url"].replace("%{width}", "1920").replace("%{height}", "1080")
                url = url.replace("{width}", "1920").replace("{height}", "1080")
                r = requests.get(url, timeout=30)
                r.raise_for_status()
                with open(out_path, "wb") as f:
                    f.write(r.content)
                return out_path
        except Exception as e:
            last_err = e
    raise RuntimeError(f"couldn't get a picture from their streams ({last_err})")
