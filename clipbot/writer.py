"""Titles, descriptions and the spoken hook, in your channel's style.

With an Anthropic API key, Claude writes a title for each clip from what was said.
Without one, ClipBot picks from your fallback_titles list in config.yaml.
"""
import json
import os
import random
import re

DEFAULT_EXAMPLES = [
    "chillin gone wrong",
    "he was not ready for this",
    "chat could not believe it",
    "this went downhill fast",
    "worst timing ever",
]


def _title(streamer, phrase):
    phrase = phrase.strip().strip('"').rstrip(".").lower()
    return f"{streamer.lower()}: {phrase}"[:95]


MORE_FALLBACKS = [
    "nobody saw this coming", "this was not the plan", "it only got worse from here", "chat called it",
    "he really said that", "that escalated quickly", "the reaction says it all", "he was so close",
    "instant regret", "this is why we watch", "he did not see that coming", "peak stream moment",
    "this one hurt", "absolute chaos", "he cannot catch a break", "certified classic",
    "he thought he had it", "the timing on this", "this is too funny", "chat lost it",
    "he did not think this through", "the confidence was unmatched", "this went sideways fast",
    "nobody was ready for this", "he will never live this down", "the way this ended", "pure panic",
    "he had one job", "this is peak content", "it all fell apart", "you could not script this",
    "the reaction was everything", "things got real quick", "plot twist", "he spoke too soon",
    "chat saw it coming", "rock bottom", "he was so confident", "the comeback nobody expected",
    "worst decision of the stream", "he really tried", "it was going so well", "not like this",
    "this escalated out of nowhere", "he was not prepared", "the most chaotic moment",
    "the audacity", "this is why he streams", "the silence after this", "that did not go as planned",
]


BY_KIND = {
    "jumpscare": ["that jumpscare got him", "he was not ready for that jumpscare", "jumpscare of the year",
                  "his reaction to this jumpscare", "the jumpscare nobody expected", "he jumped so hard"],
    "scream": ["he screamed so loud", "the scream at the end", "this scream was real", "chat heard that scream",
               "he could not hold that scream in", "screamed like never before"],
    "laughing": ["he could not stop laughing", "this had him crying laughing", "he lost it", "the laugh at the end",
                 "he was dying laughing", "this broke him"],
}



STOP = set("""a about above after again against all almost also am an and any are aren't around as at back
be because been before being below between both but by can can't cannot could couldn't did didn't do does
doesn't doing don't down during each even ever every few for from further get gets getting go goes going
gone gonna got gotta had hadn't has hasn't have haven't having he he'd he'll he's her here here's hers
herself him himself his how how's i i'd i'll i'm i've if in into is isn't it it's its itself just know
let let's like literally look looking made make makes making man many maybe me might more most much must my
myself never no nor not now of off oh ok okay on once one only or other our ours out over own please pretty
put really right said same say saying says see seen she she'd she'll she's should shouldn't so some something
somebody someone stuff such sure take than thank thanks that that's the their theirs them then there there's
these they they'd they'll they're they've thing things think this those though through to too try trying
under until up upon us very wait wanna want wanted was wasn't way we we'd we'll we're we've well went were
weren't what what's when where which while who who's whole why will with won't would wouldn't yeah yes yet
you you'd you'll you're you've your yours yourself bro dude guys chat lol lmao actually honestly basically
anyway anyways alright already always another anything everything nothing time today little big good bad
gonna gotta kinda sorta hey huh uh um hmm ah wow damn dang shit fuck fucking crazy insane real""".split())

TEMPLATES = {
    "": ["the {kw} situation got out of hand", "{kw} went so wrong", "he was not ready for the {kw}",
         "nobody expected the {kw}", "it was all because of the {kw}", "the {kw} had chat going crazy",
         "he should have left the {kw} alone", "the {kw} plan failed instantly", "he got humbled by the {kw}",
         "the {kw} moment chat won't forget", "this is why you never trust the {kw}", "the {kw} turned on him",
         "he really thought the {kw} would work", "the {kw} changed everything", "one {kw} ruined it all"],
    "jumpscare": ["the {kw} jumpscare got him", "he did not see the {kw} coming", "the {kw} scared him so bad",
                  "{kw} jumpscare of the year", "the {kw} came out of nowhere", "he jumped at the {kw}"],
    "scream": ["the {kw} made him scream", "he screamed at the {kw}", "the {kw} had him screaming",
               "he lost it over the {kw}", "the {kw} pushed him over the edge"],
    "laughing": ["the {kw} had him crying laughing", "he could not stop laughing at the {kw}", "the {kw} broke him",
                 "he lost it at the {kw}", "the {kw} was too funny"],
}


EXTRA_SKIP = set("""single every round again still since another other else enough first last next
watching camping moving running looking playing trying saying getting coming talking going doing
moved looked played tried came went seen gave took told asked called started wanted needed
whole whatever somehow someone everyone anyone nobody everybody probably definitely seriously
literally instead without within behind beside across inside outside toward towards though although
better worse best worst great nice cool funny hard easy fast slow close away again almost
minute minutes second seconds hour hours today tomorrow yesterday night stream streams
explore believe remember happen happens happened understand imagine appear appears disappear
creepy scary weird random serious crazy insane stupid literally finally suddenly quickly""".split())


# words that make a spoken line feel like a catchy, clip-worthy moment
PUNCHY = set("""what no way how why bro dude stop wait run help god jesus scared insane crazy
nah yo ayo oh won win lost clutch never ever actually literally hell bruh omg oof yikes
dead dying bruh nope yep facts chill relax careful behind him her they coming gone done
hello goodbye please please please""".split())
# cues that back up an emotion so we don't slap the wrong label on a title
LAUGH_CUES = ("haha", "ahah", "lmao", "lol", "crying", "can't breathe", "cant breathe", "dying", "hilarious")
SCARE_CUES = ("oh my god", "what was that", "no no", "jesus", "scared", "behind", "run", "aaa", "ahh", "oh no", "what the")


def _clean_line(p):
    p = p.strip().strip('"').strip()
    words = p.split()
    lead = {"so", "and", "but", "um", "uh", "like", "okay", "ok", "well", "yeah", "then", "cause", "because"}
    while words and words[0].lower().strip(",.") in lead:
        words = words[1:]
    return " ".join(words).strip(" ,.-").lower()


def best_quote(transcript):
    """Pick the catchiest line actually said in the clip - a real quote is accurate by definition."""
    best, best_score = None, 0.0
    for raw in re.split(r"[.!?\n]+", transcript):
        line = _clean_line(raw)
        words = line.split()
        n = len(words)
        if n < 2 or n > 9:
            continue
        content = [w for w in words if w.strip(",'") not in STOP]
        if not content:
            continue
        low = " " + line + " "
        score = min(len(content), 3) * 0.4
        if "!" in raw:
            score += 1.5
        if "?" in raw:
            score += 1.0
        score += 1.6 * sum(1 for w in words if w.strip(",'!?") in PUNCHY)
        seen = set()                                             # repeated word: "no no no", "what what"
        if any(w in seen or seen.add(w) for w in [x.strip(",'!?") for x in words]):
            score += 1.3
        if n <= 6:
            score += 0.8
        if score > best_score:
            best_score, best = score, line
    return best if best_score >= 2.6 else None


KIND_TAGS = {
    "jumpscare": ["scary", "horror", "jumpscare"],
    "scream": ["scary", "funnymoments"],
    "laughing": ["funny", "funnymoments", "lmao"],
    "special": ["insane", "crazy"],
}
REACH_TAGS = ["shorts", "fyp", "viral", "trending"]        # broad reach
GENERIC_STREAM = ["twitch", "twitchclips", "gaming", "streamer", "streamerclips"]


def choose_hashtags(title, kind="", streamer="", game="", is_local=False, base_tags=(), limit=14):
    """Pick a mix of reach + content tags for one clip, so it gets in front of more people.
    Content-aware: pulls from the title, the moment type, the game and the streamer."""
    def norm(t):
        return "#" + re.sub(r"[^a-z0-9]", "", str(t).lower())

    picked, seen = [], set()

    def add(t):
        h = norm(t)
        if len(h) > 2 and h not in seen:
            seen.add(h); picked.append(h)

    for t in REACH_TAGS:                                     # always-on reach
        add(t)
    for t in KIND_TAGS.get(kind, ["funnymoments"]):         # what kind of moment it is
        add(t)
    if game:
        add(game); add(game + "clips")
    if streamer and not is_local:
        add(streamer); add(streamer + "clips")
    for t in base_tags:                                     # detected tags (often the game) - keep these
        add(t.lstrip("#"))
    for w in keywords(title or ""):                         # a couple of words actually in the clip
        add(w)
    for t in (GENERIC_STREAM if not is_local else ["myclips", "contentcreator"]):
        add(t)
    return picked[:limit]


def keywords(transcript, streamer=""):
    """What the moment is about: words that get repeated (the raptor... the raptor...), not filler."""
    import collections
    words = [w.strip("'") for w in re.findall(r"[a-zA-Z][a-zA-Z']{2,}", transcript.lower())]
    skip = STOP | EXTRA_SKIP | {streamer.lower()}
    good = [w for w in words if len(w) >= 4 and w not in skip and "'" not in w
            and not w.endswith(("ing", "ly", "ed"))]
    counts = collections.Counter(good)
    repeated = [w for w, c in sorted(counts.items(), key=lambda kv: (-kv[1], -len(kv[0]))) if c >= 2]
    return repeated[:2]          # a word said only once is usually not what the clip is about


def _kind_supported(kind, transcript):
    """Only let a title use jumpscare/scream/laughing wording if the words back it up,
    so we stop mislabeling calm moments as jumpscares."""
    low = transcript.lower()
    if kind == "laughing":
        return any(c in low for c in LAUGH_CUES)
    if kind in ("jumpscare", "scream"):
        return any(c in low for c in SCARE_CUES)
    return False


def unique_offline_phrase(streamer, transcript, kind, avoid):
    used = {t.split(":", 1)[-1].strip().lower() for t in avoid}
    # 1) best: a real line from the clip (accurate because it was actually said)
    q = best_quote(transcript)
    if q and q not in used and 2 <= len(q.split()) <= 9:
        return q
    # 2) a phrase built around what the clip is about; only use emotion wording if the words support it
    kws = keywords(transcript, streamer)
    tmpl = TEMPLATES[""][:]
    if _kind_supported(kind, transcript):
        tmpl = TEMPLATES.get(kind, []) + tmpl
    options = [t.format(kw=kw) for kw in kws for t in tmpl]
    random.shuffle(options)
    for o in options:
        if o.lower() not in used:
            return o
    return None


def write_meta(streamer, transcript, cfg, context="", avoid=(), kind=""):
    examples = cfg.get("title_examples") or DEFAULT_EXAMPLES
    fallback = list(dict.fromkeys((cfg.get("fallback_titles") or examples) + MORE_FALLBACKS))
    # only mix in emotion-flavored generic lines when the words actually back up that emotion
    if kind in BY_KIND and _kind_supported(kind, transcript):
        fallback = BY_KIND[kind] + fallback
    used = {t.split(":", 1)[-1].strip().lower() for t in avoid}
    fresh = [f for f in fallback if f.lower() not in used] or fallback
    built = unique_offline_phrase(streamer, transcript, kind, avoid)   # built from what was said
    if not built and kind in BY_KIND and _kind_supported(kind, transcript):
        emo = [f for f in BY_KIND[kind] if f.lower() not in used]      # a supported emotion beats a random line
        if emo:
            built = random.choice(emo)
    meta = {"title": _title(streamer, built or random.choice(fresh)), "hook": "",
            "tags": [streamer, "stream highlights", "funny moments"]}

    if cfg.get("provider") == "anthropic" and os.environ.get("ANTHROPIC_API_KEY") and transcript.strip():
        try:
            import anthropic
            ex = "\n".join(f"- {streamer.lower()}: {e}" for e in examples)
            ex = "\n".join(f"- {streamer.lower()}: {e}" for e in examples)
            prompt = (
                f"Here's the transcript of a short clip from {streamer}'s livestream"
                + (f" (stream title: \"{context[:150]}\")" if context else "")
                + (f". Audio analysis says this moment is mainly: {kind}" if kind else "") + ":\n\n"
                f"\"\"\"{transcript[:3000]}\"\"\"\n\n"
                "Write metadata for a YouTube Short / TikTok in this channel's style.\n"
                f"Title style examples:\n{ex}\n\n"
                "Title phrase rules: all lowercase, 3 to 8 words, says WHAT HAPPENED specifically "
                "(mention the game if it's clear), casual, no emojis/hashtags/quotes, never misleading.\n"
                "Hook rules: an on-screen line under 9 words shown for the first 3 seconds. It must add "
                "context or a take the viewer can't see on screen (e.g. 'third rage quit today', "
                "'chat warned him 5 minutes earlier') - NOT a description of what's happening.\n\n"
                "Return ONLY JSON with keys:\n"
                "phrase: the title phrase only (without the streamer's name)\n"
                "hook: the on-screen hook line\n"
                "game: the game name if clear, else empty\n"
                "tags: up to 5 short tags")
            r = anthropic.Anthropic().messages.create(
                model=cfg.get("model", "claude-haiku-5-5"), max_tokens=300,
                messages=[{"role": "user", "content": prompt}])
            data = json.loads(re.search(r"\{.*\}", r.content[0].text, re.S).group(0))
            if data.get("phrase"):
                meta["title"] = _title(streamer, data["phrase"])
            if data.get("hook"):
                meta["hook"] = data["hook"]
            if data.get("game"):
                meta["game"] = data["game"]
            if data.get("tags"):
                meta["tags"] = [streamer] + [t for t in data["tags"] if t][:6]
        except Exception as e:
            print(f"    title writer fell back to your list ({e})")
    return meta
