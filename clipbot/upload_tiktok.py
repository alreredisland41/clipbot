"""TikTok upload through the official Content Posting API."""
import json
import os
import time

import requests

API = "https://open.tiktokapis.com/v2"
TOKEN = "tiktok_token.json"
MB = 1024 * 1024


def save_token(data):
    data["expires_at"] = time.time() + int(data.get("expires_in", 0)) - 60
    with open(TOKEN, "w") as f:
        json.dump(data, f)


class TikTok:
    def __init__(self, client_key, client_secret):
        self.key, self.secret = client_key, client_secret
        if not os.path.exists(TOKEN):
            raise RuntimeError("No TikTok login yet - run:  python tiktok_auth.py")

    def _token(self):
        with open(TOKEN) as f:
            tok = json.load(f)
        if time.time() > tok.get("expires_at", 0):
            r = requests.post(f"{API}/oauth/token/", timeout=30, data={
                "client_key": self.key, "client_secret": self.secret,
                "grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
            r.raise_for_status()
            tok = r.json()
            save_token(tok)
        return tok["access_token"]

    def _post(self, path, body):
        r = requests.post(f"{API}/{path}", json=body, timeout=60, headers={
            "Authorization": f"Bearer {self._token()}", "Content-Type": "application/json; charset=UTF-8"})
        data = r.json()
        if r.status_code != 200 or data.get("error", {}).get("code") not in (None, "ok"):
            raise RuntimeError(f"TikTok {path}: {data.get('error')}")
        return data["data"]

    def upload(self, path, title, mode="draft"):
        size = os.path.getsize(path)
        if size <= 64 * MB:
            chunk, count = size, 1
        else:
            chunk = 10 * MB
            count = size // chunk          # last chunk takes the remainder
        source = {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}
        if mode == "direct":
            info = self._post("post/publish/creator_info/query/", {})
            opts = info.get("privacy_level_options", [])
            privacy = "PUBLIC_TO_EVERYONE" if "PUBLIC_TO_EVERYONE" in opts else opts[0]
            init = self._post("post/publish/video/init/", {
                "post_info": {"title": title, "privacy_level": privacy},
                "source_info": source})
        else:
            init = self._post("post/publish/inbox/video/init/", {"source_info": source})

        with open(path, "rb") as f:
            for i in range(count):
                start = i * chunk
                end = size - 1 if i == count - 1 else start + chunk - 1
                f.seek(start)
                data = f.read(end - start + 1)
                r = requests.put(init["upload_url"], data=data, timeout=300, headers={
                    "Content-Type": "video/mp4", "Content-Length": str(len(data)),
                    "Content-Range": f"bytes {start}-{end}/{size}"})
                if r.status_code not in (200, 201, 206):
                    raise RuntimeError(f"TikTok chunk upload failed: {r.status_code} {r.text[:200]}")
        return init["publish_id"]
