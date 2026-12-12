"""ClipBot PC checkup: finds problems on this computer and fixes what it safely can.

Run it with fix_my_pc.bat (close ClipBot first). Send a screenshot of the summary if anything is red.
"""
import importlib
import os
import shutil
import socket
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
OK, WARN, BAD = "OK  ", "WARN", "FIX!"
results = []


def report(status, what, detail=""):
    results.append((status, what, detail))
    print(f"[{status}] {what}" + (f" - {detail}" if detail else ""), flush=True)


def pip(*args):
    return subprocess.run([sys.executable, "-m", "pip", *args, "--disable-pip-version-check"],
                          capture_output=True, text=True)


# 1. Python
v = sys.version_info
if v >= (3, 10):
    report(OK, f"Python {v.major}.{v.minor}")
else:
    report(BAD, f"Python {v.major}.{v.minor} is too old", "install Python 3.12 from python.org")

# 2. Packages (install anything missing)
need = {"yt_dlp": "yt-dlp", "numpy": "numpy", "cv2": "opencv-python>=4.8,<5", "faster_whisper": "faster-whisper",
        "edge_tts": "edge-tts", "yaml": "pyyaml", "requests": "requests", "chat_downloader": "chat-downloader",
        "anthropic": "anthropic", "googleapiclient": "google-api-python-client",
        "google_auth_oauthlib": "google-auth-oauthlib"}
missing = []
for mod, pkg in need.items():
    try:
        importlib.import_module(mod)
    except Exception:
        missing.append(pkg)
if missing:
    print("Installing missing packages:", ", ".join(missing))
    r = pip("install", *missing)
    report(OK if r.returncode == 0 else BAD, "Installed missing packages" if r.returncode == 0
           else "Couldn't install packages", ", ".join(missing))
else:
    report(OK, "All Python packages installed")

# yt-dlp goes stale fast (sites change); keep it current
r = pip("install", "-U", "-q", "yt-dlp")
report(OK if r.returncode == 0 else WARN, "yt-dlp is up to date" if r.returncode == 0 else "Couldn't update yt-dlp")

# 3. Webcam finder (OpenCV) - repair if broken
def cv_ok():
    code = ("import cv2;c=cv2.CascadeClassifier(cv2.data.haarcascades+'haarcascade_frontalface_default.xml');"
            "import sys;sys.exit(0 if not c.empty() else 1)")
    return subprocess.run([sys.executable, "-c", code], capture_output=True).returncode == 0

if cv_ok():
    report(OK, "Webcam finder (OpenCV) works")
else:
    print("Webcam finder is broken (usually OpenCV 5, which removed it) - installing OpenCV 4 (about a minute)...")
    pip("uninstall", "-y", "opencv-python", "opencv-python-headless", "opencv-contrib-python",
        "opencv-contrib-python-headless")
    pip("install", "--no-cache-dir", "opencv-python>=4.8,<5")   # OpenCV 5 removed the face finder
    report(OK if cv_ok() else BAD, "Webcam finder repaired" if cv_ok() else "Webcam finder still broken",
           "" if cv_ok() else "send a screenshot of this window")

# 4. FFmpeg
ff = shutil.which("ffmpeg")
if not ff or not shutil.which("ffprobe"):
    report(BAD, "FFmpeg not found", "run setup_windows.bat, then close and reopen this window")
else:
    filters = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    report(OK if " ass " in filters else BAD, "FFmpeg installed" + ("" if " ass " in filters else
           " but can't draw captions"), "" if " ass " in filters else "reinstall: winget install Gyan.FFmpeg")
    nv = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=256x256:d=0.2",
                         "-c:v", "h264_nvenc", "-f", "null", "-"], capture_output=True)
    report(OK, "Video editing on " + ("NVIDIA GPU (fast)" if nv.returncode == 0 else "CPU (fine)"))

# 5. Folder location
if "onedrive" in HERE.lower():
    report(BAD, "ClipBot is inside OneDrive",
           f"move this folder to C:\\ClipBot - OneDrive uploads every temp download. Now at: {HERE}")
else:
    report(OK, "Folder location", HERE)

# 6. Disk space
free_gb = shutil.disk_usage(HERE).free / 1e9
report(OK if free_gb > 20 else WARN, f"{free_gb:.0f} GB free disk space",
       "" if free_gb > 20 else "stream downloads need room - free up some space")

# 7. Config file
try:
    import yaml

    class Strict(yaml.SafeLoader):
        pass

    dupes = []

    def no_dupes(loader, node, deep=False):
        keys = [loader.construct_object(k, deep=deep) for k, _ in node.value]
        for k in set(keys):
            if keys.count(k) > 1:
                dupes.append(k)
        return loader.construct_mapping(node, deep)

    Strict.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, no_dupes)
    cfg = yaml.load(open("config.yaml", encoding="utf-8"), Loader=Strict)
    if dupes:
        report(BAD, "config.yaml has settings listed twice", ", ".join(sorted(set(map(str, dupes))))
               + " - only the LAST one counts; delete the extras")
    else:
        report(OK, "config.yaml reads fine")
    det = cfg.get("detection", {})
    tips = []
    if (cfg.get("voiceover") or {}).get("enabled"):
        tips.append("voiceover is ON (research says turn it off)")
    if det.get("clip_before", 15) > 20:
        tips.append(f"clip_before is {det.get('clip_before')} (15 recommended)")
    if (cfg.get("edit") or {}).get("max_seconds", 59) > 59:
        tips.append("max_seconds over 59 (copyright claims block longer Shorts)")
    if (cfg.get("upload", {}).get("youtube", {}) or {}).get("hours_between", 5) < 3:
        tips.append("uploads are close together")
    if (cfg.get("transcribe") or {}).get("device") == "auto":
        tips.append("transcribe device is 'auto' - set it to cpu (the GPU option got stuck before)")
    report(WARN if tips else OK, "Recommended settings", "; ".join(tips) if tips else "all good")
except FileNotFoundError:
    report(BAD, "config.yaml is missing", "copy config.example.yaml to config.yaml")
except Exception as e:
    report(BAD, "config.yaml has a mistake", str(e).splitlines()[0])

# 8. YouTube files
report(OK if os.path.exists("client_secret.json") else WARN, "client_secret.json",
       "found" if os.path.exists("client_secret.json") else "missing - YouTube uploads won't work")
report(OK if os.path.exists("youtube_token.json") else WARN, "YouTube login",
       "linked" if os.path.exists("youtube_token.json") else "run connect_youtube.bat")
work = os.path.join(HERE, "work", "clipbot.db")
report(OK if os.path.exists(work) else WARN, "ClipBot memory (work folder)",
       "found" if os.path.exists(work) else "not found - fine on a brand-new install, otherwise copy your old work folder here")

# 9. Phone access (Windows firewall)
if os.name == "nt":
    fw = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", "name=ClipBot"],
                        capture_output=True, text=True)
    if "ClipBot" in fw.stdout:
        report(OK, "Firewall lets your phone in")
    else:
        add = subprocess.run(["netsh", "advfirewall", "firewall", "add", "rule", "name=ClipBot", "dir=in",
                              "action=allow", "protocol=TCP", "localport=8765", "profile=any"],
                             capture_output=True, text=True)
        report(OK if add.returncode == 0 else WARN, "Firewall rule for the phone app",
               "added" if add.returncode == 0 else "right-click fix_my_pc.bat > Run as administrator to add it")

# 9b. Sleep settings (a sleeping PC stops everything)
if os.name == "nt":
    for what in ("standby-timeout-ac", "hibernate-timeout-ac"):
        subprocess.run(["powercfg", "/change", what, "0"], capture_output=True)
    q = subprocess.run(["powercfg", "/query", "SCHEME_CURRENT", "SUB_SLEEP"], capture_output=True, text=True).stdout
    report(OK, "Sleep turned off when plugged in", "ClipBot also keeps the PC awake while it runs")

# 10. Is ClipBot already running?
with socket.socket() as sck:
    busy = sck.connect_ex(("127.0.0.1", 8765)) == 0
report(WARN if busy else OK, "ClipBot is " + ("RUNNING - close it and run this again for repairs to take effect"
                                               if busy else "closed (good for repairs)"))

print("\n" + "=" * 60)
bad = [r for r in results if r[0] == BAD]
warn = [r for r in results if r[0] == WARN]
if not bad and not warn:
    print("Everything looks good! Start ClipBot with start_windows.bat")
else:
    print(f"{len(bad)} problem(s), {len(warn)} warning(s):")
    for s, w, d in bad + warn:
        print(f"  [{s}] {w}" + (f" - {d}" if d else ""))
    print("\nFix the FIX! items, then run this again. Screenshot this window if you're stuck.")
print("=" * 60)
