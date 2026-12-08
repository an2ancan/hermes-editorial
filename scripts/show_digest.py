#!/usr/bin/env python3
import sys, sqlite3, json, glob

if len(sys.argv) < 2:
    print("Usage: show_digest.py <TASK_ID>")
    sys.exit(1)

tid = sys.argv[1]
for db in glob.glob("/root/.hermes/kanban/**/*.db", recursive=True):
    conn = sqlite3.connect(db)
    cur = conn.cursor()
    for (t,) in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        cols = [r[1] for r in cur.execute(f"PRAGMA table_info({t})").fetchall()]
        if "task_id" in cols and "metadata" in cols:
            rows = cur.execute(f"SELECT metadata FROM {t} WHERE task_id = ? AND metadata IS NOT NULL", (tid,)).fetchall()
            for (m,) in reversed(rows):
                try:
                    data = json.loads(m)
                except Exception:
                    continue
                if any(k in data for k in ("article_digest", "post_html", "facts_digest")):
                    for key in ("source", "image_path", "article_digest", "facts_digest", "post_html"):
                        if key in data:
                            print(f"\n{'='*15} {key.upper()} {'='*15}\n{data[key]}")
                    sys.exit(0)
print("Digest/post metadata not found for", tid)
