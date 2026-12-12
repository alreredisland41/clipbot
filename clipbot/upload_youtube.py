"""YouTube upload through the official YouTube Data API."""
import os

SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.readonly"]
TOKEN = "youtube_token.json"


def service(client_secrets):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_file(TOKEN, SCOPES) if os.path.exists(TOKEN) else None
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            creds = InstalledAppFlow.from_client_secrets_file(client_secrets, SCOPES).run_local_server(port=0)
        with open(TOKEN, "w") as f:
            f.write(creds.to_json())
    return build("youtube", "v3", credentials=creds)


def upload(svc, path, title, description, tags, privacy="public"):
    from googleapiclient.http import MediaFileUpload
    body = {
        "snippet": {"title": title, "description": description, "tags": tags, "categoryId": "20"},
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }
    req = svc.videos().insert(part="snippet,status", body=body,
                              media_body=MediaFileUpload(path, mimetype="video/mp4", chunksize=-1, resumable=True))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    return resp["id"]


def recent_uploads(svc, limit=50):
    """This channel's latest uploads, by title (includes private videos)."""
    ch = svc.channels().list(part="contentDetails", mine=True).execute().get("items", [])
    if not ch:
        return {}
    uploads = ch[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    items = svc.playlistItems().list(part="snippet", playlistId=uploads, maxResults=limit).execute().get("items", [])
    import datetime as dt
    out = {}
    for i in items:
        sn = i["snippet"]
        try:
            when = dt.datetime.fromisoformat(sn.get("publishedAt", "").replace("Z", "+00:00")).timestamp()
        except ValueError:
            when = 0
        out.setdefault(sn["title"].strip(), []).append((sn["resourceId"]["videoId"], when))
    return out   # title -> [(video id, upload time)]
