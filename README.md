# ClipBot

Leave it running and it will:

1. Check your approved streamers on Twitch and YouTube
2. Find the hype moments: Twitch's most-viewed clips, plus VOD scanning for screaming/loud spikes and chat explosions (KEKW, LUL, 💀...)
3. Cut each moment and turn it into a 1080×1920 vertical short. The facecam goes on top and gameplay below; with no facecam it uses a blurred background
4. Add bold word-by-word captions (Whisper speech-to-text, runs on your PC)
5. Write a title and a spoken hook with Claude, then read the hook aloud with an AI voice while the stream audio ducks
6. Upload to YouTube Shorts and TikTok within daily limits, crediting and linking the streamer

## ⚠️ Only clip streamers who allow it
Reuploading someone's stream without permission gets Content ID claims and copyright strikes. Three strikes and YouTube deletes the channel. Many big streamers openly allow clip channels, and some even pay for them through clipping programs. Check their Discord rules or About page, or ask. ClipBot skips any streamer whose `permission:` line in `config.yaml` is empty.

YouTube also won't monetize channels that post raw reuploads, so the captions, hook and voiceover are your added value. Keep them on.

## Setup (Windows, about 30 minutes)

1. **Double-click `setup_windows.bat`.** It installs Python, FFmpeg and everything ClipBot needs. If it says Python was just installed, close the window and run it again.
   - If it can't install Python, get it from python.org and **tick "Add python.exe to PATH"** in the installer.
   - Still seeing "Python was not found"? Go to Settings → Apps → Advanced app settings → App execution aliases and turn off the two "python" ones.
2. **Edit `config.yaml`**: add your streamers. Webcam position: `auto` usually works. If it picks the wrong spot, set it by hand as fractions of the screen, e.g. `[0.0, 0.70, 0.22, 0.30]` means left edge, 70% down, 22% wide, 30% tall.
3. **Twitch API** (free, recommended): go to dev.twitch.tv/console/apps → Register, with redirect `http://localhost`. Paste the Client ID and Secret into config.
4. **Titles + hook (optional)**: set an `ANTHROPIC_API_KEY` environment variable. Without it, titles come from a simple template and there's no voiceover hook.
5. **YouTube upload**:
   - console.cloud.google.com → new project → enable **YouTube Data API v3**
   - OAuth consent screen → External → add your own Google account as a Test user
   - Credentials → Create OAuth client ID → **Desktop app** → download JSON → save as `client_secret.json` here
   - The first upload opens a browser to log in, then it remembers you.
   - ⚠️ Until Google audits your API project, videos uploaded through the API are **locked to private**. Request the audit in the Cloud console (it's free). Until then, set `privacy: private` and flip videos public in YouTube Studio.
   - The default quota allows about 6 uploads a day (`max_per_day: 6`). You can request more from Google.
6. **TikTok upload (optional)**:
   - developers.tiktok.com → create an app → add **Login Kit** + **Content Posting API**, scopes `video.upload` and `video.publish`, and register a redirect URI (any https page you own)
   - Put the client key and secret in config, set `enabled: true`, then run `python tiktok_auth.py` once
   - `mode: draft` sends each short to your TikTok inbox notification so you can tap Post (best until approved). `mode: direct` posts it, but TikTok keeps posts from unaudited apps private until your app passes their review.

## Running

```
python main.py --once --no-upload   # first test: makes shorts in work/ and doesn't upload
python main.py                      # the real thing: loops forever
```
Or double-click `start_windows.bat`. It keeps the PC awake and restarts ClipBot if it crashes.

Finished shorts are saved as `work/<streamer>/<id>/short.mp4`. Watch the first batch before turning uploads on.

## Getting reach (2026 rules)
YouTube (Oct 2026) and TikTok push down plain re-uploads. ClipBot is set up for that:
- no AI voiceover by default (narrating the screen counts as unoriginal)
- tight 20-35s clips that start near the moment and never cut off mid-sentence, max 59s
- rotating caption styles, everything kept clear of the app buttons
- titles that say what happened, plus hashtags
- 4 uploads a day per platform, 5 hours apart, rotating creators
- **Add your take**: in the Shorts tab, type a line of your own (context, opinion, joke) before approving.
  It shows on screen for the first 3 seconds and is the best way to make clips count as original.

## Phone app
While ClipBot runs, it serves a control panel that you add to your phone's home screen. The PC still does all the work. The phone lets you:
- **Home**: see what it's doing, pause or resume it, start a check now, and see today's uploads and disk use
- **Shorts**: watch each short, edit its title, and approve or reject it before it posts
- **Clip**: paste a Twitch or YouTube link (plus a time for full streams) and your PC makes that short next. This works even while ClipBot is paused.
- **Streamers**: turn streamers on or off and add new ones (a permission note is required)
- **Log**: see everything it's been doing

**At home (same Wi-Fi):** when ClipBot starts, it prints something like `📱 Phone panel: http://192.168.1.23:8765   password: storm-ember-lemon73`. Open that address in Safari and log in. Then tap Share → **Add to Home Screen**. Windows may ask to allow Python through the firewall. Say yes for private networks.

**Away from home (recommended):** install **Tailscale** (free) on your PC and your phone, and sign in to both with the same account. Then open `http://<your-PC-name>:8765` from anywhere. It's private to your devices, with no ports opened to the internet. Put that address in `dashboard.public_url` so tapping a notification opens the app.
Don't port-forward 8765 on your router. The password is good, but Tailscale is much safer.

**Turn on "Approve before upload"** in the app if you want to OK each short before it posts. Approved shorts upload within seconds. Rejected ones are deleted and never remade.

**Notifications:** install the free **ntfy** app, subscribe to a long random topic name, and put that name in `notify.ntfy_topic`. You'll get a ping when a short is ready, when it's posted, and when something fails.

**Your PC must stay on and awake.** `start_windows.bat` turns off sleep. If the app says "Can't reach your PC", the PC is asleep, off, or ClipBot isn't running.

## Memory: no duplicates, little storage
ClipBot keeps a permanent memory in `work/clipbot.db`, which is about 1 MB per few thousand shorts. Before it uses a moment, it runs three checks:

1. **Already checked?** Every VOD and Twitch clip it has looked at is remembered. A VOD that fails is retried up to 3 times, then skipped.
2. **Already used this part of the video?** It remembers the exact time range of every moment. If a Twitch clip and the VOD scan land on the same moment, the second one is skipped before anything is downloaded.
3. **Already posted something that says the same thing?** Each short keeps a tiny fingerprint of what's said in it. This catches the same moment from a different copy, such as the YouTube upload of a Twitch stream, even if it's cut differently.

Storage stays small:
- VOD audio is deleted right after scanning, and raw footage right after rendering
- Each short is deleted once every enabled platform has it. Shorts never uploaded are deleted after 14 days.
- Half-finished downloads left by crashes are cleaned up after a day
- The memory is backed up daily to `work/backups`, keeping the last 7 copies

Run `python main.py --stats` to see what it remembers and how much disk it uses.
Never delete `clipbot.db`. If you do, ClipBot forgets everything and may repost old moments. To restore it, copy the newest backup over it.

## Your own videos
In the app's **Clip** tab, use **Your own video**: pick a file, type your channel name, and tap
**Upload & make shorts**. Leave start/end empty and ClipBot finds the best moments (choose how many),
or give a start time for one specific short. Vertical phone videos stay full screen.
On your PC you can also drop videos into the **my_videos** folder; they're picked up automatically.
Every short has a **⬇ Save** button in the Shorts tab to download it.

## Teaching ClipBot each streamer's camera
When you add a streamer, the app asks you to box their camera on a real frame from their stream.
ClipBot then searches every clip for that look (it follows the camera if it moves, and learns more
pictures as it goes). If it can't confirm the camera, it uses the blurred layout instead of guessing.
Tap **📷 Camera** on a streamer any time to redo it.

## VTubers and cameras it can't find
In the app's Streamers tab, tap **📷 Camera** on a streamer, drag a box around their camera or avatar on
a picture from their latest stream, and tap **Save box**. "No camera" uses the blurred layout,
"Auto-find" goes back to face detection.

## Automatic updates
Set `auto_update: repo:` in config.yaml to your GitHub repo (e.g. alreredisland41/clipbot).
ClipBot checks it every 30 minutes (and when you tap **Check for updates** in the app), installs new
versions between shorts, backs up the old version to backup_previous/, and restarts itself.
Your config.yaml, work, my_videos and logins are never touched.
If an update ever misbehaves: close ClipBot and run **rollback.bat**.

## Updating
Update zips only contain program files. Close ClipBot, then unzip the update **into your ClipBot folder**
and say yes to replacing files. Your config.yaml, work folder (memory), client_secret.json and
youtube_token.json are never in an update, so they're never touched. New settings show up in
config.example.yaml; ClipBot uses sensible defaults for anything missing from your config.

## Something wrong on your PC?
Close ClipBot and double-click **fix_my_pc.bat**. It checks Python, packages, the webcam finder,
FFmpeg, the OneDrive folder problem, mistakes in config.yaml, YouTube files and the phone firewall,
and fixes what it can.

## Tips
- Have a GPU (NVIDIA)? Whisper runs about 10× faster. `model: medium` gives better captions.
- Scanning a long VOD downloads its audio (around 300–600 MB for 8 hours), so leave room on your disk.
- Change the voice: run `edge-tts --list-voices` and copy a name into `voiceover.voice`.
- Twitch clips are usually the strongest picks because viewers already chose them. VOD scanning finds the ones nobody clipped.
