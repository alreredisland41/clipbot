"""Undo the last automatic update (puts back backup_previous/). Run with rollback.bat."""
import json
import os
import shutil
import sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
backup = os.path.join(HERE, "backup_previous")
if not os.path.isdir(backup):
    raise SystemExit("No backup found - nothing to roll back.")
bad = ""
try:
    bad = json.load(open(os.path.join(HERE, "VERSION"), encoding="utf-8")).get("sha", "")
except Exception:
    pass
for dirpath, _, files in os.walk(backup):
    for f in files:
        rel = os.path.relpath(os.path.join(dirpath, f), backup)
        os.makedirs(os.path.dirname(os.path.join(HERE, rel)) or HERE, exist_ok=True)
        shutil.copy2(os.path.join(dirpath, f), os.path.join(HERE, rel))
# don't auto-install that same version again
db = os.path.join(HERE, "work", "clipbot.db")
if bad and os.path.exists(db):
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
    c.execute("INSERT OR REPLACE INTO meta VALUES('update_skip', ?)", (bad,))
    c.commit()
print("Rolled back to the previous version. ClipBot won't reinstall that update; the next new one installs normally.")
