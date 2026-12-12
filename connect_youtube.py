"""One-time: link the YouTube channel ClipBot uploads to.  Run:  python connect_youtube.py"""
import os
import yaml

from clipbot import upload_youtube

cfg = yaml.safe_load(open("config.yaml", encoding="utf-8"))["upload"]["youtube"]
secrets = cfg.get("client_secrets", "client_secret.json")
if not os.path.exists(secrets):
    raise SystemExit(f"Missing {secrets}. Follow 'YouTube upload' in the README to download it from Google Cloud.")
if os.path.exists(upload_youtube.TOKEN):
    if input("A channel is already linked. Link a different one? (y/n) ").lower().startswith("y"):
        os.remove(upload_youtube.TOKEN)

print("A browser window will open. Sign in, then PICK YOUR NEW CLIPS CHANNEL when Google asks.")
svc = upload_youtube.service(secrets)
items = svc.channels().list(part="snippet", mine=True).execute().get("items", [])
if not items:
    print("Signed in, but this Google login has no YouTube channel. Run again and pick the right channel.")
else:
    print(f"\n✔ Linked to: {items[0]['snippet']['title']}")
    print("If that's the wrong channel, run this again and answer y.")
