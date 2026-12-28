#!/usr/bin/env python3
import argparse
import json
import sqlite3
import time

DB_PATH = "/root/.hermes/kanban/boards/editorial/kanban.db"

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--task-id", required=True)
    p.add_argument("--author", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--run-id", type=int, default=None)
    args = p.parse_args()

    now = int(time.time())
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    row = cur.execute("SELECT id, status FROM tasks WHERE id = ?", (args.task_id,)).fetchone()
    if not row:
        print(f"ERROR: Task {args.task_id} not found")
        return

    # Определяем структуру таблицы комментариев и событий
    cols = [c[1] for c in cur.execute("PRAGMA table_info(tasks)")]
    set_parts = ["status = 'done'"]
    params = []
    if "claim_lock" in cols:
        set_parts.append("claim_lock = NULL")
    if "claimed_by" in cols:
        set_parts.append("claimed_by = NULL")

    cur.execute(f"UPDATE tasks SET {', '.join(set_parts)} WHERE id = ?", (*params, args.task_id))

    tables = {r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "task_comments" in tables:
        cur.execute(
            "INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?, ?, ?, ?)",
            (args.task_id, args.author, f"Отклонено: {args.reason}", now),
        )
    if "task_events" in tables:
        cur.execute(
            "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                        (args.task_id, args.run_id, "rejected", json.dumps({"author": args.author, "reason": args.reason}, ensure_ascii=False), now),
        )

    conn.commit()
    conn.close()
    print(f"OK: Task {args.task_id} rejected and closed (reason: {args.reason})")

if __name__ == "__main__":
    main()
