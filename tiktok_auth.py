"""One-time TikTok login. Run:  python tiktok_auth.py"""
import secrets
import urllib.parse

import requests
import yaml

from clipbot.upload_tiktok import API, save_token

cfg = yaml.safe_load(open("config.yaml", encoding="utf-8"))["upload"]["tiktok"]
redirect = input("Redirect URI registered in your TikTok developer app: ").strip()
url = "https://www.tiktok.com/v2/auth/authorize/?" + urllib.parse.urlencode({
    "client_key": cfg["client_key"], "response_type": "code",
    "scope": "user.info.basic,video.upload,video.publish",
    "redirect_uri": redirect, "state": secrets.token_hex(8)})
print("\n1) Open this link, log in and approve:\n\n" + url)
back = input("\n2) Paste the full address you were sent to: ").strip()
code = urllib.parse.parse_qs(urllib.parse.urlparse(back).query)["code"][0]
r = requests.post(f"{API}/oauth/token/", timeout=30, data={
    "client_key": cfg["client_key"], "client_secret": cfg["client_secret"], "code": code,
    "grant_type": "authorization_code", "redirect_uri": redirect})
r.raise_for_status()
save_token(r.json())
print("TikTok connected. Saved tiktok_token.json")
