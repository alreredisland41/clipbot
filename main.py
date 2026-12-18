"""ClipBot: finds hype moments from approved streamers, makes vertical shorts, uploads them.

    python main.py              run forever (leave it on)
    python main.py --once       one pass, then stop
    python main.py --no-upload  make shorts but don't upload (good for a first test)
    python main.py --upload-only
    python main.py --stats      what it remembers + disk use

While it runs, open the phone panel address it prints (add it to your home screen).
"""
import argparse
import json
import os
import random

# quiet harmless model-download warnings
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")
import warnings
warnings.filterwarnings("ignore", module="huggingface_hub")
import re
import shutil
import sys
import time
import traceback

import yaml

from clipbot import control, dashboard, dedup, detect, edit, learn, notify, sources, updater, voice, writer
from clipbot.control import activity, log, my_videos_folder, own_streamer
from clipbot.db import DB
from clipbot.kick import Kick, KickBlocked
from clipbot.transcribe import transcribe



def _size(path):
    """File size, or 0 if the file vanished (downloads delete temp pieces constantly)."""
    try:
        return os.path.getsize(path)
    except OSError:
        return 0

def panel_link(cfg):
    return (cfg.get("dashboard") or {}).get("public_url") or None


def safe(s):
    return re.sub(r"[^A-Za-z0-9_-]+", "_", s)[:60]


def tighten(words, length, nominal_end=None, max_extra=6.0):
    """Cut dead air at the start; let the last sentence finish instead of chopping it.
    Returns (trim_start, trim_end) in seconds relative to the downloaded clip."""
    start = 0.0
    if words and 1.2 < words[0][0] < 6:
        start = max(0.0, words[0][0] - 0.4)
    end = length
    if nominal_end is not None and nominal_end < length:
        end = nominal_end
        spoken = [w for w in words if w[0] < nominal_end + max_extra]
        for i, w in enumerate(spoken):
            if w[0] < end and w[1] + 0.5 > end:            # a word crosses the cut: finish it
                end = w[1] + 0.5
                for nxt in spoken[i + 1:]:                 # and keep going while the sentence flows
                    if nxt[0] - (end - 0.5) > 0.5:
                        break
                    end = nxt[1] + 0.5
                break
        end = min(end, nominal_end + max_extra, length)
    return start, end


def make_short(s, cfg, db, source_id, url, start=None, end=None, video=None, score=0.0,
               context="", extend=0.0, kind="", fix=None):
    """Make one short. Checks memory before downloading and again before rendering.
    fix: when you reported a problem with a short, a redo with an override
    ({'no_cam': True} to drop a misplaced webcam, {'pad': True} to keep more at the edges).
    A redo skips the duplicate checks on purpose."""
    name = s["name"]
    dd = cfg.get("dedup", {})
    force_no_cam = bool(fix and fix.get("no_cam"))
    # Check 1 (free): have we already used this stretch of this video? (skipped for a redo)
    if not fix and db.overlaps(video, start, end, dd.get("min_overlap", 0.3)):
        log(f"  skip: already used {video} around {start:.0f}s")
        return "duplicate"
    d = os.path.join(cfg["work_dir"], safe(name), safe(source_id) + (f"_{int(start)}" if start else ""))
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, "short.mp4")
    activity(f"downloading a moment from {name}")
    log(f"  downloading {url}" + (f" [{start:.0f}s-{end:.0f}s]" if start is not None else ""))
    raw = sources.download_video(url, os.path.join(d, "raw"), start,
                                 (end + extend) if end is not None else None)

    # muted audio check (Twitch mutes copyrighted music in past streams)
    try:
        ld = detect.audio_loudness(raw)
        muted = int((ld < float(cfg["detection"].get("mute_db", 12))).sum())
        if len(ld) and muted >= 3:
            log(f"  skipped: audio is muted for {muted}s of this clip (Twitch muted it)")
            db.add_moment(video, start, end, name)
            shutil.rmtree(d, ignore_errors=True)
            return "muted"
    except Exception:
        pass
    activity(f"writing captions for {name}")
    log("  transcribing")
    tc = cfg["transcribe"]
    words, text = transcribe(raw, tc["model"], tc["device"])

    # Check 2: does what's said match a short we already made (e.g. same stream on YouTube)?
    fp = dedup.fingerprint(text)
    twin = None if fix else dedup.find_duplicate(fp, db.fingerprints(name), dd.get("text_similarity", 0.5))
    if twin:
        log(f"  skip: same moment as an earlier short (\"{twin['title']}\")")
        db.add_moment(video, start, end, name)
        shutil.rmtree(d, ignore_errors=True)
        return "duplicate"

    # tighten: skip dead air at the start, finish the last sentence at the end
    length = voice.duration(raw)
    nominal = (end - start) if (start is not None and end is not None and extend) else None
    t0, t1 = tighten(words, length, nominal, extend)
    if fix and fix.get("pad"):            # you said it cut off abruptly: keep the whole padded window
        t0, t1 = 0.0, length
    t1 = min(t1, t0 + float(cfg["edit"].get("max_seconds", 59)))
    if s.get("campaign"):                               # campaign rule: never post a clip under the minimum
        min_len = float((s.get("campaign_data") or {}).get("min_len", 7.0))
        if t1 - t0 < min_len:
            log(f"  skipped: clip is {t1 - t0:.1f}s, under the campaign's {min_len:.0f}s minimum")
            shutil.rmtree(d, ignore_errors=True)
            return "tooshort"
    words = [(a - t0, b - t0, w) for a, b, w in words if a >= t0 - 0.05 and a < t1]
    log(f"  clip {t1 - t0:.0f}s (trimmed {t0:.1f}s of dead air)" if t0 else f"  clip {t1 - t0:.0f}s")

    recent_titles = [r[0] for r in db.c.execute("SELECT title FROM clips WHERE streamer=?", (name,))]
    meta = writer.write_meta(name, text, cfg["llm"], context, avoid=recent_titles, kind=kind)
    hook_audio, hook_len, hook_text = None, 0.0, ""
    vo = cfg.get("voiceover") or {}
    if meta.get("hook"):
        hook_text = meta["hook"]                     # shown on screen as a text hook
        if vo.get("enabled", False):                 # spoken too, only if you turned it on
            hook_audio, hook_len = voice.speak(hook_text, vo["voice"], os.path.join(d, "hook.mp3"))

    size, _ = edit.probe(raw)
    setting = s.get("webcam", "auto")
    locked = isinstance(setting, dict) and setting.get("lock")
    if force_no_cam:                             # you said the webcam was wrong: drop it, use blurred/split
        cam = None
        log("  camera: skipped (redo without the floating webcam)")
    elif locked:                                 # you locked the spot: always use it, no checks
        cam = edit.resolve_webcam(setting.get("box"), raw, size)
        log("  camera: locked spot")
    else:
        cam = edit.resolve_webcam(setting, raw, size)
    if not force_no_cam and s.get("webcam", "auto") == "auto":
        frames = os.path.join(cfg["work_dir"], "frames")
        os.makedirs(frames, exist_ok=True)
        aref = os.path.join(frames, re.sub(r"[^A-Za-z0-9_-]", "_", name) + "_autocam.png")
        last = json.loads(db.get_meta("auto_cam_last", "{}"))
        if cam:      # found it: remember the spot and what it looks like
            try:
                edit.save_ref_from_video(raw, cam, aref)
                last[name] = [cam[0] / size[0], cam[1] / size[1], cam[2] / size[0], cam[3] / size[1]]
                db.set_meta("auto_cam_last", json.dumps(last))
            except Exception:
                pass
        elif name in last and os.path.exists(aref):   # missed it: check the last known spot
            try:
                guess = edit.resolve_webcam(last[name], raw, size)
                box, why = edit.verify_cam(raw, guess, aref)
                if why.startswith("camera is where") or why.startswith("camera MOVED"):
                    cam = box
                    log(f"  face finder missed the webcam - found it at its usual spot ({why})")
            except Exception:
                pass
    if not force_no_cam and isinstance(s.get("webcam"), list):
        refs = edit.cam_refs_dir(cfg["work_dir"], name)
        old_ref = os.path.join(cfg["work_dir"], "frames", re.sub(r"[^A-Za-z0-9_-]", "_", name) + "_cam.png")
        if not os.path.isdir(refs) and os.path.exists(old_ref):      # camera picture saved by an older version
            os.makedirs(refs, exist_ok=True)
            shutil.copy(old_ref, os.path.join(refs, "you.png"))
        try:
            cam, why = edit.find_cam(raw, cam, refs)
            log(f"  camera: {why}")
        except Exception as e:
            log(f"  camera check skipped ({e})")
    # boring filter: automatic picks where the screen is still AND hardly anyone talks get dropped
    strong_event = kind in ("jumpscare", "scream", "laughing")      # these already passed the quality bar
    if score < 500 and not strong_event and cfg["detection"].get("skip_boring", True):
        try:
            motion = edit.gameplay_motion(raw, cam)
            talk = len(words) / max(1.0, t1 - t0)
            if motion < 1.5 and talk < 1.0:
                log(f"  skipped: nothing happening (gameplay motion {motion:.1f}, talking {talk:.1f} words/s)")
                db.add_moment(video, start, end, name)
                shutil.rmtree(d, ignore_errors=True)
                return "boring"
        except Exception:
            pass
    # jump cuts: shrink dead air (no talking, no sudden sounds) down to a quick beat
    if cfg["edit"].get("cut_silence", True):
        try:
            wfile = [(a + t0, b + t0, w) for a, b, w in words]           # back to clip-file time
            keep = edit.dead_air_plan(raw, wfile, t0, t1, cfg["edit"])
            removed = (t1 - t0) - sum(b - a for a, b in keep)
            if removed >= 1.5 and len(keep) > 1:
                raw_cut = edit.apply_cuts(raw, os.path.join(d, "raw_cut.mp4"), keep)
                words = edit.remap_words(wfile, keep)
                log(f"  cut {removed:.1f}s of dead air ({len(keep) - 1} pause{'s' if len(keep) > 2 else ''})")
                raw, t0, t1 = raw_cut, 0.0, sum(b - a for a, b in keep)
        except Exception as e:
            log(f"  dead-air cut skipped ({e})")
    layout = edit.choose_layout(raw, cam, words, voice.duration(raw), cfg["edit"])
    face_x = None
    if size[1] <= size[0] and s.get("webcam") != "none" and not force_no_cam:
        try:
            face_x = edit.full_cam_face(raw, cam)        # full-screen webcam? don't show them twice
        except Exception:
            face_x = None
        if face_x is not None:
            layout = "fullcam"
    activity(f"editing a short for {name}")
    vertical = size[1] > size[0]
    log("  rendering (" + ("vertical video, full screen" if vertical else
                            "full-screen webcam, one crop" if layout == "fullcam" else
                            "webcam focus" if layout == "cam" else
                            f"webcam {cam}" if cam else "no webcam, blurred layout") + ")")
    style = edit.pick_style(cfg["edit"])
    # TikTok-style subject-following punch-in zoom for single-subject clips (and all campaign clips)
    single = vertical or layout in ("fullcam", "cam")
    use_dynamic = cfg["edit"].get("dynamic_zoom", True) and (s.get("campaign") or single)
    done = False
    if use_dynamic:
        try:
            pops = edit.zoom_beats(raw, t0, t1 - t0)
            log(f"  dynamic reframe + punch-in zoom ({len(pops)} beats)")
            done = edit.render_dynamic(raw, out, words, cfg["edit"], hook_text, hook_audio, hook_len,
                                       vo.get("duck_volume", 0.25), style, t0, t1 - t0, pops)
        except Exception as e:
            log(f"  dynamic reframe hit a snag ({str(e)[:80]}); using the normal layout")
            done = False
    if not done:
        edit.render(raw, out, words, cam, cfg["edit"], hook_text, hook_audio, hook_len,
                    vo.get("duck_volume", 0.25), layout, style, t0, t1 - t0, face_x)

    campaign = s.get("campaign")
    warn = ""
    if campaign:                                   # paid campaign: compliant caption + rule checks
        from clipbot import campaigns
        cd = s.get("campaign_data") or {}
        phrase = meta["title"]
        prefix = name.lower() + ": "
        if phrase.lower().startswith(prefix):          # drop the long campaign name from the title
            phrase = phrase[len(prefix):]
        title, _changed = campaigns.scrub_title(phrase, cd)            # strip FaZe etc. from our title
        meta["title"] = title
        desc = campaigns.caption_for(title, cd)                        # title + #LOVEANDJUSTICE + @hardscope
        warn = campaigns.compliance_warnings(text, title, cd)
        if db.fingerprint_in_other_campaign(fp, campaign):
            warn = (warn + "; " if warn else "") + "same moment already used for another campaign - don't double-submit"
        tags = cd.get("hashtags", [])
    else:
        credit = s.get("credit") or ""
        tags = [f"#{safe(name).lower().replace('_', '')}", "#twitch", "#streamerclips", "#gaming"]
        if meta.get("game"):
            tags.insert(1, "#" + re.sub(r"[^a-z0-9]", "", meta["game"].lower()))
        if s.get("local"):
            tags = [t for t in tags if t not in ("#twitch", "#streamerclips")] + ["#shorts"]
            desc = f"{meta['title']}\n\n" + " ".join(tags[:5])
        else:
            desc = (f"{meta['title']}\n\nClip from {name}'s stream. Go support them: {credit}\n\n"
                    + " ".join(tags[:5]))
    db.add_clip(name, source_id, out, meta["title"], desc, meta.get("tags", []), fp, video, start, end, score, kind)
    if campaign:
        new_id = db.c.execute("SELECT MAX(id) FROM clips").fetchone()[0]
        db.set_clip_fields(new_id, campaign_id=campaign, warn=warn, approval="auto")
    db.add_moment(video, start, end, name)
    log(f"  ✔ made: {meta['title']}")
    control.jobs_wake.set()          # upload it now (if no approval is needed) without waiting for the scan
    need = control.require_approval(cfg, db)
    notify.push(cfg, f"New short: {name}", meta["title"] + ("\nTap to approve it" if need else ""),
                panel_link(cfg))
    # keep only the finished short; everything else in the folder goes
    for f in os.listdir(d):
        if f != "short.mp4" and not (cfg.get("keep_raw_files") and f.startswith("raw")):
            os.remove(os.path.join(d, f))
    return "done"


def process_streamer(s, cfg, db, twitch):
    if s.get("local"):          # your own videos are handled when you upload/drop them
        return
    if not s.get("approved"):
        log(f"SKIP {s['name']}: no 'permission' note")
        return
    if not s.get("enabled", True):
        return
    if db.campaign_job_active():        # a paid campaign scan is waiting/running - give it the CPU first
        return
    log(f"== {s['name']}")
    activity(f"checking {s['name']}")
    det = cfg["detection"]
    waiting = db.waiting_count()
    if waiting >= det.get("max_waiting", 25):
        log(f"  {waiting} shorts already waiting to upload - not making more until some go up")
        return

    # 1) Clips viewers already made on Twitch (cheapest and usually the best moments)
    if twitch and s.get("twitch") and det["use_twitch_clips"]:
        for c in twitch.top_clips(s["twitch"], det["twitch_clip_hours"], det["twitch_clips_per_check"]):
            sid = "twclip:" + c["id"]
            if db.seen(sid) or c["view_count"] < det["twitch_clip_min_views"]:
                continue
            # where this clip sits inside its VOD, so the VOD scan won't pick it again
            video, a, b = None, None, None
            if c.get("video_id") and c.get("vod_offset") is not None:
                video = "twitch:" + c["video_id"]
                a, b = float(c["vod_offset"]), float(c["vod_offset"]) + float(c.get("duration") or 30)
            try:
                if db.overlaps(video, a, b):
                    log(f"  skip clip {c['id']}: moment already used")
                else:
                    # viewer-picked clips rank above auto-found moments; more views = better
                    import math
                    make_short(s, cfg, db, sid, c["url"], video=video,
                               score=50 + 10 * math.log10(max(1, c["view_count"])),
                               context=c.get("title", ""))
                    db.add_moment(video, a, b, s["name"])
                db.mark(sid, s["name"])
            except Exception as e:
                log(f"  clip failed: {e}")
                db.mark_failed(sid, s["name"])

    # 1b) Most-viewed Kick clips
    kick = None
    if s.get("kick"):
        kc = cfg.get("kick") or {}
        kick = Kick(kc.get("cookies_from_browser", ""))
        if det["use_twitch_clips"]:
            try:
                for c in kick.top_clips(s["kick"], det["twitch_clips_per_check"]):
                    sid = "kickclip:" + c["id"]
                    if db.seen(sid) or c["view_count"] < det["twitch_clip_min_views"]:
                        continue
                    try:
                        import math
                        make_short(s, cfg, db, sid, c["direct_url"] or c["url"],
                                   score=50 + 10 * math.log10(max(1, c["view_count"])), context=c["title"])
                        db.mark(sid, s["name"])
                    except Exception as e:
                        log(f"  kick clip failed: {e}")
                        db.mark_failed(sid, s["name"])
            except KickBlocked as e:
                log(f"  Kick clips: {e}. Tip: set kick: cookies_from_browser: firefox in config.yaml, "
                    "or paste Kick links in the Clip tab.")
                kick = None

    # 2) Scan full VODs for loud moments + chat spikes
    feeds = []
    if s.get("kick") and kick:
        feeds.append("kick:" + s["kick"])
    if s.get("twitch"):
        feeds.append(f"https://www.twitch.tv/{s['twitch']}/videos?filter=archives&sort=time")
    if s.get("youtube"):
        feeds += sources.youtube_feeds(s["youtube"], det.get("youtube_videos", False))
    for feed in feeds:
        try:
            # newest first; older ones get worked through a few per check
            n = max(det["vods_per_check"], det.get("look_back", 1))
            vods = kick.vods(feed[5:], n) if feed.startswith("kick:") else sources.list_recent_vods(feed, n)
        except KickBlocked as e:
            log(f"  Kick streams: {e}. Tip: set kick: cookies_from_browser: firefox in config.yaml.")
            continue
        except Exception as e:
            log(f"  couldn't list {feed}: {e}")
            continue
        todo = [v for v in vods if not v.get("live") and not db.seen(v["id"])][:det["vods_per_check"]]
        if any(v.get("live") for v in vods):
            log("  skipping a stream that's still live - it gets scanned once it ends")
        left = sum(1 for v in vods if not v.get("live") and not db.seen(v["id"])) - len(todo)
        if left > 0:
            site = ("Kick" if feed.startswith("kick:") else "Twitch" if "twitch.tv" in feed
                    else ("YouTube videos" if feed.endswith("/videos") else "YouTube streams"))
            log(f"  {left} older {site} left to scan - more next check")
        for v in todo:
            if db.waiting_count() >= det.get("max_waiting", 25):
                log("  upload queue is full - pausing scans")
                return
            log(f" scanning VOD: {v['title'][:70]}")
            activity(f"scanning a {s['name']} stream for hype moments")
            d = os.path.join(cfg["work_dir"], safe(s["name"]), safe(v["id"]))
            os.makedirs(d, exist_ok=True)
            try:
                log("  downloading stream audio (can take 10-30 min for long streams)")
                audio = sources.download_audio(v["url"], os.path.join(d, "audio"))
                try:
                    feats = detect.audio_features(audio)
                    loud = feats["loud"]
                finally:
                    os.remove(audio)        # the big file never stays on disk
                chat = None
                if det.get("use_chat", True):
                    activity(f"reading chat replay for a {s['name']} stream")
                    log("  reading chat replay (max %d min)" % det.get("chat_max_minutes", 10))
                    chat = detect.chat_activity(v["url"], len(loud), det["chat_lag"],
                                                det.get("chat_max_minutes", 10))
                moments = detect.find_moments(loud, chat, dict(det, skip_start_minutes=det.get("skip_start_minutes", 8), kind_weights=learn.weights(db)),
                                              feats)
                log(f"  found {len(moments)} moments (chat {'used' if chat is not None else 'not available'})")
                if moments:
                    log("  moments: " + ", ".join(f"{k} @{(a + det['clip_before']) // 60}m" for a, b, sc, k in moments))
                for a, b, score, kind in moments:
                    try:
                        make_short(s, cfg, db, v["id"], v["url"], a, b, v["video"], score=score, kind=kind,
                                   context=v.get("title", ""),
                                   extend=float(det.get("finish_sentence", 6)))
                    except Exception as e:
                        log(f"  moment at {a}s failed: {e}")
                db.mark(v["id"], s["name"])
            except Exception:
                log("  VOD failed (will retry next round, up to 3 times):\n" + traceback.format_exc())
                notify.push(cfg, "ClipBot problem", f"Couldn't scan a {s['name']} stream. It'll retry.")
                db.mark_failed(v["id"], s["name"])


def process_local(s, cfg, db, path, count=0, start=None, end=None):
    """Make shorts from one of your own video files."""
    key = "local:" + sources.local_key(path)
    det = cfg["detection"]
    length = sources.video_length(path) or 0
    fname = os.path.basename(path)
    if start is not None:                                    # you picked the moment
        return make_short(s, cfg, db, f"{key}:{int(start)}", path, start, end or start + 40, key,
                          score=1000, context=fname)
    if length <= float(cfg["edit"].get("max_seconds", 59)) + 1:   # short video: use the whole thing
        return make_short(s, cfg, db, key, path, 0, length, key, score=500, context=fname)
    activity(f"finding the best moments in {fname}")
    log(f"  scanning your video {fname} ({length / 60:.0f} min) for the best moments")
    feats = detect.audio_features(path)
    loud = feats["loud"]
    n = count or int((cfg.get("my_videos") or {}).get("shorts_per_video", 4))
    gap = max(30.0, min(float(det["min_gap"]), length / (n * 2)))   # shorter videos: moments can be closer
    moments = detect.find_moments(loud, None, dict(det, clips_per_vod=n, min_gap=gap, skip_start_minutes=0, kind_weights=learn.weights(db)), feats)
    if not moments:                                          # nothing stood out: take the loudest bit
        mid = float(loud.argmax()) if len(loud) else length / 2
        moments = [(max(0, mid - 15), min(length, mid + 12), 1.0, "hype")]
    log(f"  found {len(moments)} moments")
    results = []
    for a, b, score, kind in moments:
        try:
            results.append(make_short(s, cfg, db, key, path, a, b, key, score=score, kind=kind, context=fname,
                                      extend=float(det.get("finish_sentence", 6))))
        except Exception as e:
            log(f"  moment at {a:.0f}s failed: {e}")
    db.mark(key, s["name"])
    return "done" if "done" in results else (results[0] if results else "failed")


def valid_video(path):
    """True if the file is a real, playable video with a duration (not an HTML error page etc.)."""
    try:
        return voice.duration(path) > 1.0
    except Exception:
        return False


def campaign_submit_reminders(cfg, db):
    """Nudge you once when a posted campaign clip is near the 30-min submit deadline."""
    warned = set(json.loads(db.get_meta("submit_warned", "[]")))
    changed = False
    for c in db.c.execute(
            "SELECT id, title, posted_at FROM clips WHERE campaign_id IS NOT NULL "
            "AND posted_at IS NOT NULL AND submitted=0 AND published_url IS NOT NULL").fetchall():
        left = 30 * 60 - (time.time() - c["posted_at"])
        if 0 < left <= 8 * 60 and c["id"] not in warned:        # ~8 min before the window closes
            notify.push(cfg, "Submit your clip soon",
                        f"\"{c['title']}\" - about {int(left // 60)} min left to submit it to the campaign",
                        panel_link(cfg))
            warned.add(c["id"])
            changed = True
    if changed:
        db.set_meta("submit_warned", json.dumps(sorted(warned)))


def campaign_cfg(cfg, d):
    """A copy of the config tuned for a campaign: longer, complete moments (20-45s), 1080x1920,
    and the campaign's minimum never trimmed away. Leaves the real config untouched."""
    import copy
    c = copy.deepcopy(cfg)
    c["edit"] = dict(c.get("edit", {}))
    c["edit"]["max_seconds"] = float(d.get("target_max", 45))
    c["edit"]["out_w"] = int(d.get("export_w", 1080))
    c["edit"]["out_h"] = int(d.get("export_h", 1920))
    c["detection"] = dict(c.get("detection", {}))
    c["detection"]["clip_before"] = 8.0                 # grab the lead-in so the moment makes sense alone
    c["detection"]["clip_after"] = float(d.get("target_max", 45)) - 12
    c["detection"]["skip_boring"] = True
    return c


def process_campaign(cfg, db, campaign_id, count=0):
    """Download (or find) a campaign's episode and cut compliant shorts from it."""
    from clipbot import campaigns
    c = db.get_campaign(campaign_id)
    if not c:
        raise ValueError("campaign not found")
    d = c["data"]
    s = campaigns.as_streamer(c)
    # find the source file: a local path, or download the Dropbox/direct link
    def record_error(msg):
        d["last_error"] = msg
        db.update_campaign(campaign_id, d)

    def fail(msg, bad_path=None):
        if bad_path:
            try:
                os.remove(bad_path)
            except OSError:
                pass
        record_error(msg)
        raise ValueError(msg)

    path = (d.get("source_path") or "").strip()
    # use a cached file only if it's actually a valid video; otherwise fall through and re-download
    if path and os.path.exists(path) and not valid_video(path):
        d["source_path"] = ""
        path = ""
    if not path or not os.path.exists(path):
        url = (d.get("source_url") or "").strip()
        if not url:
            raise ValueError("add a Dropbox link or a local file for this campaign first")
        folder = os.path.join(cfg["work_dir"], "campaigns", str(campaign_id))
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "episode.mp4")
        activity(f"downloading campaign footage for {c['name']}")
        log(f"🎬 downloading campaign source for {c['name']}")
        try:
            if sources.is_direct_file_url(url):
                sources.fetch_to_file(url, path)        # Dropbox / direct .mp4 link
            else:
                sources.download_full_video(url, path)  # YouTube / Twitch / other video page
        except Exception as e:
            fail(f"couldn't download that link - {str(e)[:150]}", path if os.path.exists(path) else None)
        if not valid_video(path):                   # make sure it's really playable before committing
            fail("that link didn't give a playable video. Use a YouTube link, a direct .mp4 link, or a "
                 "Dropbox 'Copy link' set to 'Anyone with the link' - not a webpage or a locked file", path)
        d["source_path"] = path
        d["last_error"] = ""
        db.update_campaign(campaign_id, d)
    ccfg = campaign_cfg(cfg, d)
    n = count or int(d.get("shorts_per_episode", 6))
    log(f"🎯 scanning campaign episode for {c['name']} ({n} clips)")
    return process_local(s, ccfg, db, path, count=n)


def queue_dropped_videos(cfg, db):
    """Videos you drop into the my_videos folder on your PC get queued automatically."""
    folder = my_videos_folder(cfg)
    for f in sorted(os.listdir(folder)):
        path = os.path.join(folder, f)
        if not f.lower().endswith(sources.VIDEO_EXTS) or not os.path.isfile(path):
            continue
        if db.has_job_for(path) or db.seen("local:" + sources.local_key(path)):
            continue
        if time.time() - os.path.getmtime(path) < 20:          # still being copied in
            continue
        name = own_streamer(cfg, db, db.get_meta("my_name"), path)
        db.add_job(path, name)
        log(f"📁 new video in my_videos: {f} - queued")


def redo_short(cfg, db, clip_id, problem):
    """You tapped Problem on a short. Rebuild that same moment with a targeted fix.
    Needs a Twitch/Kick/YouTube source with saved timing; your own uploads can't be redone."""
    c = db.get_clip(clip_id)
    if not c:
        raise ValueError("that short is gone")
    url = sources.url_from_video_key(c["video"])
    if not url or c["start"] is None or c["end"] is None:
        return "cantfix"                      # no source to pull from (upload or clip with no timing)
    names = {x["name"]: x for x in control.all_streamers(cfg, db)}
    s = names.get(c["streamer"])
    if not s:
        return "cantfix"

    start, end = c["start"], c["end"]
    fix, extend = {}, 0.0
    if problem == "webcam":
        fix = {"no_cam": True}                                   # drop the misplaced webcam
    elif problem == "abrupt":
        start, extend = max(0.0, start - 3), 4.0                 # grab a bit more on each side
        fix = {"pad": True}
    elif problem == "captions":
        fix = {}                                                 # a plain redo re-writes the captions
    else:                                                        # "other" / anything unknown: safest combo
        start, extend = max(0.0, start - 2), 3.0
        fix = {"no_cam": True, "pad": True}

    log(f"🔧 redo of short #{clip_id} - problem: {problem}")
    result = make_short(s, cfg, db, f"redo{clip_id}:{int(time.time())}", url, start, end,
                        c["video"], score=max(900, c["score"] or 0), extend=extend, fix=fix)
    if result == "done":
        db.set_approval(clip_id, "problem")                      # retire the bad one (not a taste reject)
        try:
            if c["path"] and os.path.exists(c["path"]):
                os.remove(c["path"])
        except OSError:
            pass
        db.file_gone(clip_id)
        notify.push(cfg, "Fixed a short", f"Redid {c['streamer']}'s short ({problem}) - check it in the app",
                    panel_link(cfg))
    return result


def make_compilation(cfg, db, clip_ids, title=""):
    """Join several finished shorts into one video, in the given order, then cut any
    dead air across the joins. Saves it as a new short you can watch, save or post."""
    import subprocess
    parts = []
    streamers = []
    for cid in clip_ids:
        c = db.get_clip(cid)
        if c and not c["file_deleted"] and c["path"] and os.path.exists(c["path"]):
            parts.append(c["path"])
            if c["streamer"] and c["streamer"] not in streamers:
                streamers.append(c["streamer"])
    if len(parts) < 2:
        raise ValueError("pick at least 2 shorts that still have their video")

    d = os.path.join(cfg["work_dir"], "compilations", str(int(time.time())))
    os.makedirs(d, exist_ok=True)
    joined = os.path.join(d, "joined.mp4")
    activity("joining your clips")
    log(f"🎬 combining {len(parts)} shorts into one video")

    # concat with re-encode (the filter handles clips that differ slightly) and a scale guard
    # so every part is the same size before they're stitched together.
    inp = []
    for p in parts:
        inp += ["-i", p]
    n = len(parts)
    streams = "".join(f"[v{i}][{i}:a]" for i in range(n))
    pre = "".join(f"[{i}:v]scale=1080:1920:force_original_aspect_ratio=decrease,"
                  f"pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1[v{i}];" for i in range(n))
    subprocess.run(["ffmpeg", "-y", "-v", "error", *inp,
                    "-filter_complex", f"{pre}{streams}concat=n={n}:v=1:a=1[v][a]",
                    "-map", "[v]", "-map", "[a]",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", joined], check=True)

    # cut dead air across the whole thing (re-transcribe just to find the talking)
    final = joined
    try:
        activity("trimming dead air")
        tc = cfg["transcribe"]
        words, _ = transcribe(joined, tc["model"], tc["device"])
        dur = voice.duration(joined)
        keep = edit.dead_air_plan(joined, words, 0.0, dur, cfg["edit"])
        removed = dur - sum(b - a for a, b in keep)
        if removed >= 1.5:
            final = os.path.join(d, "compilation.mp4")
            edit.apply_cuts(joined, final, keep)
            log(f"  trimmed {removed:.0f}s of dead air from the compilation")
    except Exception as e:
        log(f"  (kept the join as-is, dead-air trim skipped: {e})")

    who = ", ".join(streamers[:4]) or "various"
    name = (title or "").strip()[:95] or f"best of {who}"
    credit = "  ".join(f"support {s} on their stream!" for s in streamers[:4])
    desc = f"{name}\n\nA compilation of clips from {who}. {credit}"
    db.add_clip("Compilation", f"combine:{int(time.time())}", final, name, desc, [],
                "", None, None, None, score=900)
    log(f"  ✔ compilation ready: {name}")
    return "done"


def run_phone_jobs(cfg, db):
    """Clips you sent from your phone. These run even while ClipBot is paused."""
    while True:
        job = db.next_job()
        if not job:
            return
        if str(job["url"]).startswith("campaign:"):           # scan a paid-campaign episode
            db.set_job(job["id"], "working")
            try:
                result = process_campaign(cfg, db, int(job["url"].split(":", 1)[1]))
                db.set_job(job["id"], result)
            except Exception as e:
                log(f"  campaign scan failed: {e}")
                db.set_job(job["id"], "failed", str(e)[:200])
                notify.push(cfg, "Campaign scan failed", str(e)[:200])
            continue
        if str(job["url"]).startswith("refix:"):              # you reported a problem: redo the short
            db.set_job(job["id"], "working")
            try:
                _, cid, problem = job["url"].split(":", 2)
                result = redo_short(cfg, db, int(cid), problem)
                db.set_job(job["id"], result, None if result == "done" else "couldn't redo this one")
            except Exception as e:
                log(f"  redo failed: {e}")
                db.set_job(job["id"], "failed", str(e)[:200])
            continue
        if str(job["url"]).startswith("combine:"):            # join several shorts into one
            db.set_job(job["id"], "working")
            try:
                ids = [int(x) for x in job["url"][len("combine:"):].split(",") if x]
                result = make_compilation(cfg, db, ids, job["streamer"] or "")
                db.set_job(job["id"], result)
            except Exception as e:
                log(f"  combine failed: {e}")
                db.set_job(job["id"], "failed", str(e)[:200])
                notify.push(cfg, "Combine failed", str(e)[:200])
            continue
        names = {x["name"]: x for x in control.all_streamers(cfg, db)}
        s = names.get(job["streamer"])
        if not s or not s["approved"]:
            db.set_job(job["id"], "failed", "streamer not found or not allowed")
            continue
        db.set_job(job["id"], "working")
        log(f"📱 working on clip request #{job['id']}")
        try:
            if sources.is_local(job["url"]):                  # your own video file
                result = process_local(s, cfg, db, job["url"], job.get("count") or 0, job["start"], job["end"])
                db.set_job(job["id"], result, "already made shorts of this video" if result == "duplicate" else None)
                continue
            if job["start"] is None:
                length = sources.video_length(job["url"])
                if length and length > 180:
                    raise ValueError("that's a full stream - add the start time of the moment")
            result = make_short(s, cfg, db, f"phone:{job['id']}", job["url"], job["start"], job["end"],
                                sources.video_key_for(job["url"]) if job["start"] is not None else None,
                                score=1000)          # you picked it yourself = best
            db.set_job(job["id"], result, "already made a short of this moment" if result == "duplicate" else None)
        except Exception as e:
            log(f"  clip request failed: {e}")
            db.set_job(job["id"], "failed", str(e)[:200])
            notify.push(cfg, "Clip request failed", str(e)[:200])


def phone_worker(cfg, db_path, uploads=True):
    """Runs phone clip requests and approved uploads right away, even while a long scan is going."""
    import threading
    db = DB(db_path)

    def loop():
        while True:
            woken = control.jobs_wake.wait(10)
            control.jobs_wake.clear()
            try:
                before = db.stats()["shorts made"]
                queue_dropped_videos(cfg, db)
                run_phone_jobs(cfg, db)
                campaign_submit_reminders(cfg, db)
                made = db.stats()["shorts made"] > before
                if uploads and (woken or made) and not control.is_paused(db):
                    upload_pending(cfg, db)
            except Exception:
                log("phone request failed:\n" + traceback.format_exc())

    threading.Thread(target=loop, daemon=True).start()


def maybe_update(cfg, db, force=False):
    """Check GitHub for a new ClipBot version and install it when nothing is in the middle of happening."""
    au = cfg.get("auto_update") or {}
    if not au.get("repo"):
        if force:
            log("⬆ auto-update isn't set up yet (auto_update: repo in config.yaml)")
        return
    last = float(db.get_meta("update_checked", "0"))
    if not force and time.time() - last < float(au.get("check_minutes", 30)) * 60:
        return
    db.set_meta("update_checked", time.time())
    try:
        new, msg = updater.check(cfg)
    except Exception as e:
        log(f"⬆ couldn't check for updates ({str(e)[:100]})")
        return
    skip = db.get_meta("update_skip", "")
    if not new or new["sha"] == skip:
        if force:
            log(f"⬆ ClipBot is {msg if not new else 'on the version you rolled back to'}")
        return
    age = db.working_jobs_age()
    busy = age is not None
    # a forced check (you tapped "Check for updates") pushes past a job stuck 20+ min
    force_past = force and busy and age > 20 * 60
    if (busy and not force_past) or control.upload_lock.locked():
        if force and busy:
            log("⬆ update ready - the current job is still going; it'll install once that finishes")
        else:
            log("⬆ update ready - waiting until the current short/upload finishes")
        return
    if force_past:
        log("⬆ the current job has been stuck a while - clearing it and updating")
        db.abandon_stuck_jobs()
    log(f"⬆ installing update: {new['message']}")
    try:
        updater.install(cfg, new)
    except Exception as e:
        log(f"⬆ update failed, keeping the current version ({str(e)[:150]})")
        notify.push(cfg, "ClipBot update failed", str(e)[:150], priority="high")
        return
    notify.push(cfg, "ClipBot updated", new["message"])
    log("⬆ update installed - restarting ClipBot")
    sys.exit(updater.RESTART_CODE)


def _remove_short(db, row):
    folder = os.path.dirname(row["path"] or "")
    if folder and os.path.isdir(folder):
        shutil.rmtree(folder, ignore_errors=True)
    db.file_gone(row["id"])


def housekeeping(cfg, db):
    """Delete video files we no longer need. The memory of them stays in the database."""
    st = cfg.get("storage", {})
    freed = 0
    enabled = [p for p in ("youtube", "tiktok") if cfg["upload"][p]["enabled"]]
    if st.get("delete_after_upload", True):
        for r in db.finished(enabled):
            freed += os.path.getsize(r["path"]) if os.path.exists(r["path"]) else 0
            _remove_short(db, r)
    for r in db.rejected_with_files():          # you said no on your phone
        freed += os.path.getsize(r["path"]) if os.path.exists(r["path"]) else 0
        _remove_short(db, r)
    for r in db.stale(st.get("delete_unuploaded_after_days", 14)):
        freed += os.path.getsize(r["path"]) if os.path.exists(r["path"]) else 0
        _remove_short(db, r)
    # leftovers from crashes: half-downloaded files and empty folders
    work = cfg["work_dir"]
    for root, dirs, files in os.walk(work, topdown=False):
        if os.path.abspath(root).startswith(os.path.abspath(os.path.join(work, "backups"))):
            continue
        for f in files:
            p = os.path.join(root, f)
            if f.endswith((".part", ".ytdl", ".temp")) or f.startswith(("audio.", "raw.")):
                if time.time() - os.path.getmtime(p) > 86400:
                    freed += os.path.getsize(p)
                    os.remove(p)
        if root != work and not os.listdir(root):
            os.rmdir(root)
    if freed:
        log(f"cleanup freed {freed / 1e6:.0f} MB")
    b = db.backup_if_due(os.path.join(work, "backups"), st.get("backups_to_keep", 7))
    if b:
        log(f"memory backed up to {b}")


def show_stats(cfg, db):
    for k, v in db.stats().items():
        print(f"  {k:<28}{v}")
    total = sum(_size(os.path.join(r, f)) for r, _, fs in os.walk(cfg["work_dir"]) for f in fs)
    print(f"  {'disk used by work folder':<28}{total / 1e6:.1f} MB")
    print(f"  {'memory file size':<28}{os.path.getsize(db.path) / 1e3:.0f} KB")


def pick_order(rows, db, platform):
    """Best short from the creator posted least recently; never the same creator twice in a row
    unless they're the only one with shorts waiting."""
    if not rows:
        return rows
    last = db.last_posted_by_streamer(platform)
    newest = max(last.items(), key=lambda kv: kv[1])[0] if last else None
    by = {}
    for r in rows:
        by.setdefault(r["streamer"], []).append(r)
    for lst in by.values():
        lst.sort(key=lambda r: -(r["score"] or 0))
    order = sorted(by, key=lambda name: (name == newest, last.get(name, 0)))
    out = []
    while any(by.values()):
        for name in order:
            if by[name]:
                out.append(by[name].pop(0))
    return out


def upload_pending(cfg, db):
    with control.upload_lock:
        _upload_pending(cfg, db)


def _upload_pending(cfg, db):
    up = cfg["upload"]
    need = control.require_approval(cfg, db)
    if up["youtube"]["enabled"]:
        from clipbot import upload_youtube
        rows = pick_order(db.pending("youtube", need), db, "youtube")
        room = up["youtube"]["max_per_day"] - db.uploads_last_day("youtube")
        gap = float(up["youtube"].get("hours_between", 3)) * 3600
        if gap > 0:
            wait = db.last_upload_at("youtube") + gap - time.time()
            if rows and wait > 0:
                log(f"next YouTube upload in {wait / 3600:.1f}h (spacing them out)")
                room = 0
            room = min(room, 1)
        if rows and room > 0:
            activity("uploading to YouTube")
            svc = upload_youtube.service(up["youtube"]["client_secrets"])
            try:
                already = upload_youtube.recent_uploads(svc)
            except Exception as e:
                log(f"couldn't check recent YouTube uploads ({e}); uploading anyway")
                already = {}
            known = {r2["youtube_id"] for r2 in db.recent_clips(500) if r2.get("youtube_id")}
            for r in rows[:room]:
                # same title, uploaded AFTER this short was made, and not one we already know about
                # = a copy of THIS short that got posted before ClipBot could record it
                match = [vid for vid, when in already.get(r["title"].strip(), [])
                         if when >= r["created_at"] - 120 and vid not in known]
                if match:
                    db.uploaded(r["id"], "youtube", match[0])
                    log(f"already on YouTube, not uploading again: {r['title']}")
                    continue
                try:
                    vid = upload_youtube.upload(svc, r["path"], r["title"], r["description"],
                                                [t for t in r["tags"].split(",") if t], up["youtube"]["privacy"])
                    db.uploaded(r["id"], "youtube", vid)
                    log(f"↑ YouTube: https://youtube.com/shorts/{vid}")
                    notify.push(cfg, "Posted to YouTube", r["title"], f"https://youtube.com/shorts/{vid}")
                except Exception as e:
                    db.failed(r["id"], "youtube")
                    log(f"YouTube upload failed: {e}")
                    notify.push(cfg, "YouTube upload failed", f"{r['title']}\n{str(e)[:150]}", priority="high")
                    if "quota" in str(e).lower():
                        break
    if up["tiktok"]["enabled"]:
        from clipbot.upload_tiktok import TikTok
        rows = pick_order(db.pending("tiktok", need), db, "tiktok")
        room = up["tiktok"]["max_per_day"] - db.uploads_last_day("tiktok")
        gap = float(up["tiktok"].get("hours_between", 3)) * 3600
        if gap > 0:
            if rows and db.last_upload_at("tiktok") + gap > time.time():
                room = 0
            room = min(room, 1)
        if rows and room > 0:
            activity("uploading to TikTok")
            tt = TikTok(up["tiktok"]["client_key"], up["tiktok"]["client_secret"])
            for r in rows[:room]:
                try:
                    pid = tt.upload(r["path"], r["title"] + " #fyp #streamer", up["tiktok"]["mode"])
                    db.uploaded(r["id"], "tiktok", pid)
                    log(f"↑ TikTok ({up['tiktok']['mode']}): {pid}")
                    notify.push(cfg, "Sent to TikTok", r["title"] + (
                        "\nOpen TikTok inbox to post it" if up["tiktok"]["mode"] == "draft" else ""))
                except Exception as e:
                    db.failed(r["id"], "tiktok")
                    log(f"TikTok upload failed: {e}")
                    notify.push(cfg, "TikTok upload failed", f"{r['title']}\n{str(e)[:150]}", priority="high")


def stop_windows_pausing():
    """Clicking in a Windows console window freezes the program ("Select" mode). Turn that off."""
    if os.name != "nt":
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-10)
        mode = ctypes.c_uint32()
        if k.GetConsoleMode(h, ctypes.byref(mode)):
            k.SetConsoleMode(h, (mode.value & ~0x0040) | 0x0080)   # QuickEdit off
    except Exception:
        pass


def keep_pc_awake():
    """Tell Windows not to sleep while ClipBot runs (like a video player does). The screen can still turn off."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    except Exception:
        pass


def main():
    stop_windows_pausing()
    keep_pc_awake()
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--upload-only", action="store_true")
    ap.add_argument("--stats", action="store_true", help="show what ClipBot remembers and disk use")
    args = ap.parse_args()

    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise SystemExit(f"{tool} not found - install FFmpeg and add it to PATH (see README).")

    cfg = yaml.safe_load(open(args.config, encoding="utf-8"))
    cfg.setdefault("streamers", [])
    os.makedirs(cfg["work_dir"], exist_ok=True)
    db = DB(os.path.join(cfg["work_dir"], "clipbot.db"))
    stuck = db.abandon_stuck_jobs()     # clear any job left 'working' by a crash, so updates aren't blocked
    if stuck:
        log(f"⚠ cleared {stuck} stuck job(s) from last run")
    from clipbot import campaigns
    campaigns.seed_default(db)          # add the HardScope campaign once (edit/add more in the app)
    if args.stats:
        return show_stats(cfg, db)
    sources.KICK_COOKIES_BROWSER = (cfg.get("kick") or {}).get("cookies_from_browser", "")
    tw = cfg.get("twitch_api") or {}
    twitch = sources.TwitchAPI(tw["client_id"], tw["client_secret"]) if tw.get("client_id") else None
    control.state["log_file"] = os.path.join(cfg["work_dir"], "clipbot.log")
    try:
        import cv2
        if cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml").empty():
            raise RuntimeError("face model missing")
    except Exception as e:
        log(f"⚠ Webcam finder is broken ({e}). Shorts will use the blurred layout. "
            "Close ClipBot and double-click fix_my_pc.bat to repair it.")
    if not args.once:
        dashboard.start(cfg, db.path)
        phone_worker(cfg, db.path, uploads=not args.no_upload)
        control.jobs_wake.set()                 # pick up anything already waiting

    if not args.once:
        maybe_update(cfg, db, force=True)

    while True:
        forced = control.state.pop("force", False)
        control.state["next_run"] = None
        if args.once:
            try:
                run_phone_jobs(cfg, db)
            except Exception:
                log("phone requests failed:\n" + traceback.format_exc())
        paused = control.is_paused(db) and not forced
        if not args.upload_only and not paused and db.campaign_job_active():
            log("💰 paid campaign clips first - streamer scans resume once it's done")
        elif not args.upload_only and not paused:
            ready = [x for x in control.all_streamers(cfg, db)
                     if x.get("approved") and x.get("enabled", True) and not x.get("local")]
            if not ready:
                log("⚠ No streamers to check. Add one in the Streamers tab (with a permission note), "
                    "or fill in 'permission' in config.yaml.")
            before = db.stats()["shorts made"]
            order = control.all_streamers(cfg, db)
            random.shuffle(order)                 # random starting streamer each check (and after updates)
            log("check order: " + ", ".join(x["name"] for x in order
                                            if x.get("approved") and x.get("enabled", True) and not x.get("local")))
            for s in order:
                if control.is_paused(db) and not forced:
                    break
                try:
                    process_streamer(s, cfg, db, twitch)
                except Exception:
                    log(f"{s['name']} failed:\n" + traceback.format_exc())
            if ready:
                log(f"✔ check finished: {db.stats()['shorts made'] - before} new short(s)")
                learned = learn.update(db)
                if learned:
                    log(f"🧠 learning from your picks: {learned}")
        elif paused:
            log("⏸ paused - tap Resume in the app to start checking again")
        if not args.no_upload and not control.is_paused(db):
            try:
                upload_pending(cfg, db)
            except Exception:
                log("upload step failed:\n" + traceback.format_exc())
        try:
            housekeeping(cfg, db)
        except Exception:
            log("cleanup failed:\n" + traceback.format_exc())
        if args.once:
            break
        # wait until the next check. The phone can wake us early:
        #  "Check now" -> full check right away; a clip request or approval -> just that, then keep waiting
        deadline = time.time() + cfg["loop_minutes"] * 60
        control.state["next_run"] = deadline
        log(f"next check in {cfg['loop_minutes']} min")
        while time.time() < deadline:
            activity("paused" if control.is_paused(db) else "idle")
            control.wake.clear()
            woke = control.wake.wait(max(1, min(deadline - time.time(), 600)))
            if control.state.pop("update_now", False):
                maybe_update(cfg, db, force=True)
                continue
            if not woke:
                maybe_update(cfg, db)
                continue
            if control.state.get("force"):
                break
            try:
                if not args.no_upload and not control.is_paused(db):
                    upload_pending(cfg, db)
            except Exception:
                log("phone request failed:\n" + traceback.format_exc())

if __name__ == "__main__":
    main()
