"""Spotting the same moment twice, even from a different site or a different cut.

A short's fingerprint is a set of hashed 4-word phrases from what was said.
Two shorts that share most of their phrases are the same moment.
It's tiny (a few hundred bytes), so thousands of them cost almost no storage.
"""
import hashlib
import re


def fingerprint(text):
    words = re.findall(r"[a-z0-9']+", text.lower())
    if len(words) < 12:          # too little speech to judge; time ranges still protect us
        return ""
    return " ".join(sorted({
        hashlib.md5(" ".join(words[i:i + 4]).encode()).hexdigest()[:8]
        for i in range(len(words) - 3)}))


def similarity(a, b):
    """Share of the shorter clip's phrases found in the other (handles one clip inside another)."""
    A, B = set(a.split()), set(b.split())
    if not A or not B:
        return 0.0
    return len(A & B) / min(len(A), len(B))


def find_duplicate(fp, previous, threshold=0.5):
    if not fp:
        return None
    for row in previous:
        if similarity(fp, row["fingerprint"]) >= threshold:
            return row
    return None
