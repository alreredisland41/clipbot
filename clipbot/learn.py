"""Learns from what you approve vs reject, so clip picking drifts toward your taste.

Right now it learns the one thing there's a clear signal for: which *kinds* of moment
you keep (a big laugh, a jumpscare, a scream, pure hype, chat going off). Kinds you
approve a lot get nudged up the ranking; kinds you usually reject get nudged down.

It stays gentle and only acts once a kind has enough decisions behind it, so a couple
of early rejects don't overreact. As you approve more, the nudges get more confident.
"""
import json

MIN_DECIDED = 5        # a kind needs at least this many approve/reject calls before it counts
LO, HI = 0.6, 1.5      # how far a kind's weight can move from neutral (1.0)


def _weight(approved, rejected):
    rate = approved / (approved + rejected)
    return round(max(LO, min(HI, 1.0 + (rate - 0.5))), 2)   # 50% kept = neutral, up if kept more, down if less


def update(db):
    """Recompute the weights from the current approve/reject history. Returns a short
    summary line for the log, or '' if there isn't enough to say yet."""
    stats = db.decisions_by_kind()
    weights, learned = {}, []
    for kind, d in stats.items():
        a, r = d.get("approved", 0), d.get("rejected", 0)
        if a + r >= MIN_DECIDED:
            w = _weight(a, r)
            weights[kind] = w
            pct = round(100 * a / (a + r))
            learned.append((kind, pct, w))
    db.set_meta("kind_weights", json.dumps(weights))
    if not learned:
        total = sum(d.get("approved", 0) + d.get("rejected", 0) for d in stats.values())
        db.set_meta("learned_summary", f"still learning - {total} clips judged so far, need a few more of each type")
        return ""
    learned.sort(key=lambda x: -x[2])
    liked = ", ".join(f"{k} ({p}% kept)" for k, p, w in learned if w > 1.05)
    cooled = ", ".join(f"{k} ({p}% kept)" for k, p, w in learned if w < 0.95)
    bits = []
    if liked:  bits.append("leaning into " + liked)
    if cooled: bits.append("easing off " + cooled)
    summary = "; ".join(bits) or "your taste looks even across clip types so far"
    db.set_meta("learned_summary", summary)
    return summary


def weights(db):
    """The current per-kind multipliers for scoring. Safe default: {} (everything neutral)."""
    try:
        return json.loads(db.get_meta("kind_weights", "") or "{}")
    except (ValueError, TypeError):
        return {}


def summary(db):
    return db.get_meta("learned_summary", "") or "still learning from your approvals"
