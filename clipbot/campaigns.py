"""Paid clipping campaigns (e.g. Content Rewards).

A campaign is a prerecorded video you're licensed to clip under a set of rules, plus
the tracking around it: which clips you made, posted, submitted, and what you've earned.
Campaigns live in the database and are added through the app, so new ones never need a
code change. This sits alongside the normal streamer clipping and changes none of it.
"""
import re

# political / banned keyword scan is deliberately small and conservative - it only FLAGS a
# clip for you to eyeball, it never silently drops one, because these calls need a human.
POLITICAL = ["trump", "biden", "election", "republican", "democrat", "congress", "senate",
             "abortion", "vote for", "liberal", "conservative", "president", "political party"]


def seed_default(db):
    """Add the HardScope campaign once, if it isn't there yet. Safe to call on every start."""
    if any(c["name"] == "HardScope x ClipFarm - Love & Justice Episode 6" for c in db.campaigns()):
        return
    db.add_campaign("HardScope x ClipFarm - Love & Justice Episode 6", {
        "active": True,
        "source_url": "",                 # paste the campaign's Dropbox link here
        "source_path": "",                # or point at a local MP4
        "episode_label": "Love & Justice Episode 6",
        "hashtags": ["#LOVEANDJUSTICE"],
        "mention": "@hardscope",
        "submit_url": "https://www.contentrewards.com/",
        "platforms": ["tiktok", "instagram"],     # YouTube budget is exhausted
        "pay_per_1k": 1.0,
        "min_payout": 3.0,
        "max_payout": 200.0,
        "min_len": 7.0,
        "target_min": 20.0,
        "target_max": 45.0,
        "export_w": 1080, "export_h": 1920,
        "banned_terms": ["faze"],         # no references to FaZe
        "no_political": True,
        "rules": [
            "Minimum clip length 7 seconds",
            "Every caption includes #LOVEANDJUSTICE and @hardscope",
            "No explicit content",
            "Never upload the full episode",
            "No references to FaZe",
            "No political content, commentary or messaging",
            "No misleading thumbnails, clickbait or damaging captions",
            "Don't portray HardScope negatively or stir up controversy",
            "No duplicate submissions to other agency campaigns",
            "At least 40% of audience from US / UK / Canada / Australia",
        ],
    })


def as_streamer(c):
    """Turn a campaign row into the 'streamer-like' dict make_short expects."""
    d = c["data"]
    return {
        "name": c["name"][:60],
        "permission": f"paid campaign: {d.get('episode_label', c['name'])}",
        "local": True,
        "webcam": "none",            # it's an episode, not a webcam stream
        "credit": "",
        "campaign": c["id"],
        "campaign_data": d,
    }


def caption_for(title, d):
    """Build a compliant caption: the title, then the required hashtag(s) and mention."""
    tags = list(d.get("hashtags", []))
    mention = d.get("mention", "")
    bits = [title.strip()]
    line = " ".join(tags + ([mention] if mention else []))
    if line:
        bits.append(line)
    return "\n\n".join(bits)


def scrub_title(title, d):
    """Remove anything the rules forbid from a title we generate. Returns (clean_title, changed)."""
    banned = [b.lower() for b in d.get("banned_terms", [])]
    low = title.lower()
    if any(b in low for b in banned):
        for b in banned:                                   # drop the banned word, keep the rest readable
            low = re.sub(rf"\b{re.escape(b)}\w*\b", "", low)
        cleaned = re.sub(r"\s{2,}", " ", low).strip(" -,")
        return (cleaned or "big moment from the episode"), True
    return title, False


def compliance_warnings(transcript, title, d):
    """Soft flags for a human to check before posting - never a hard block."""
    warns = []
    low = (transcript + " " + title).lower()
    for b in d.get("banned_terms", []):
        if b.lower() in low:
            warns.append(f"mentions '{b}' - rules forbid FaZe references, check before posting")
    if d.get("no_political"):
        hit = [p for p in POLITICAL if p in low]
        if hit:
            warns.append("possible political content - rules forbid it, check before posting")
    return "; ".join(warns)


def earnings(views, d):
    """$ for a clip from its views, before the campaign-wide min/max payout is applied."""
    return (max(0, int(views or 0)) / 1000.0) * float(d.get("pay_per_1k", 1.0))


def payout_summary(clips, d):
    """Totals across a campaign's clips, with the min $3 / max $200 payout rules applied."""
    posted = [c for c in clips if c.get("published_url")]
    gross = sum(earnings(c.get("views", 0), d) for c in posted)
    capped = min(gross, float(d.get("max_payout", 200.0)))
    payable = capped >= float(d.get("min_payout", 3.0))
    us_like = [c["audience_pct"] for c in posted if c.get("audience_pct") is not None]
    return {
        "posted": len(posted),
        "total_views": sum(int(c.get("views") or 0) for c in posted),
        "gross": round(gross, 2),
        "estimated": round(capped, 2),
        "payable": payable,
        "min_payout": float(d.get("min_payout", 3.0)),
        "max_payout": float(d.get("max_payout", 200.0)),
        "audience_ok": (sum(us_like) / len(us_like) >= 40) if us_like else None,
    }
