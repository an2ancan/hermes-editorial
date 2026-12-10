#!/usr/bin/env python3
import argparse
import json
import os
import re
import sqlite3
import time

DB_PATH = "/root/.hermes/kanban/boards/editorial/kanban.db"
MAX_QUEUE = int(os.environ.get("HERMES_MAX_QUEUE", "8"))


def _extract_score(title: str | None, body: str | None) -> float:
    m = re.search(r"\[Score:\s*([0-9]+(?:\.[0-9]+)?)\]", title or "", re.IGNORECASE)
    if not m:
        m = re.search(r"Score\s*:\s*([0-9]+(?:\.[0-9]+)?)", body or "", re.IGNORECASE)
    return float(m.group(1)) if m else 0.0

def main():
    parser = argparse.ArgumentParser(description="Editorial Kanban Handoff")
    parser.add_argument("--task-id", required=True, help="Task ID, e.g. t_5192ac6b")
    parser.add_argument("--to", required=True, choices=["info-summarizer", "fact-checker", "post-writer", "final-redactor", "queue"], help="Next profile assignee")
    parser.add_argument("--author", default=os.environ.get("HERMES_PROFILE", "worker"), help="Comment author")
    parser.add_argument("--comment", default="", help="Optional handoff comment")
    parser.add_argument("--metadata-file", default="", help="Optional path to JSON file with handoff metadata")
    args = parser.parse_args()

    now = int(time.time())
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    cur = conn.cursor()

    row = cur.execute("SELECT id, status, assignee, current_run_id, title, body FROM tasks WHERE id = ?", (args.task_id,)).fetchone()
    if not row:
        raise SystemExit(f"Task {args.task_id} not found")

    _, old_status, old_assignee, run_id, task_title, task_body = row

    if args.to == "queue" and MAX_QUEUE > 0:
        queue_rows = cur.execute(
            "SELECT id, title, body, created_at FROM tasks WHERE status = 'ready' AND assignee = 'queue' AND id != ?",
            (args.task_id,),
        ).fetchall()
        if len(queue_rows) >= MAX_QUEUE:
            incoming_score = _extract_score(task_title, task_body)
            weakest = min(queue_rows, key=lambda r: (_extract_score(r[1], r[2]), r[3] or 0))
            weakest_id, _, _, _ = weakest
            weakest_score = _extract_score(weakest[1], weakest[2])
            if incoming_score > weakest_score:
                cols = {c[1] for c in cur.execute("PRAGMA table_info(tasks)")}
                set_parts = ["status = 'done'"]
                if "claim_lock" in cols:
                    set_parts.append("claim_lock = NULL")
                if "claimed_by" in cols:
                    set_parts.append("claimed_by = NULL")
                cur.execute(f"UPDATE tasks SET {', '.join(set_parts)} WHERE id = ?", (weakest_id,))
                reason = f"вытеснено из очереди более сильной новостью [Score: {incoming_score:.2f}] (было {weakest_score:.2f})"
                tables = {r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "task_comments" in tables:
                    cur.execute(
                        "INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?, ?, ?, ?)",
                        (weakest_id, args.author, f"Отклонено: {reason}", now),
                    )
                if "task_events" in tables:
                    cur.execute(
                        "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, NULL, 'rejected', ?, ?)",
                        (weakest_id, json.dumps({"author": args.author, "reason": reason}, ensure_ascii=False), now),
                    )
            else:
                # Incoming ticket is weaker than all 8 queued tickets: close incoming cleanly
                cols = {c[1] for c in cur.execute("PRAGMA table_info(tasks)")}
                set_parts = ["status = 'done'"]
                if "claim_lock" in cols:
                    set_parts.append("claim_lock = NULL")
                if "claimed_by" in cols:
                    set_parts.append("claimed_by = NULL")
                cur.execute(f"UPDATE tasks SET {', '.join(set_parts)} WHERE id = ?", (args.task_id,))
                reason = f"очередь queue заполнена ({MAX_QUEUE}), Score {incoming_score:.2f} <= мин. в очереди {weakest_score:.2f}"
                tables = {r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "task_comments" in tables:
                    cur.execute(
                        "INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?, ?, ?, ?)",
                        (args.task_id, args.author, f"Отклонено: {reason}", now),
                    )
                if "task_events" in tables:
                    cur.execute(
                        "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, ?, 'rejected', ?, ?)",
                        (args.task_id, run_id, json.dumps({"author": args.author, "reason": reason}, ensure_ascii=False), now),
                    )
                conn.commit()
                print(f"SKIPPED_QUEUE_FULL: {args.task_id} rejected ({reason})")
                return

    meta_str = None
    if args.metadata_file and os.path.exists(args.metadata_file):
        with open(args.metadata_file, "r", encoding="utf-8") as f:
            meta_obj = json.load(f)
        meta_str = json.dumps(meta_obj, ensure_ascii=False)

    if args.comment.strip():
        cur.execute(
            "INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?, ?, ?, ?)",
            (args.task_id, args.author, args.comment.strip(), now),
        )

    if run_id is not None:
        if meta_str is not None:
            cur.execute(
                "UPDATE task_runs SET status = 'done', outcome = 'handoff', metadata = ?, ended_at = ? WHERE id = ?",
                (meta_str, now, run_id),
            )
        else:
            cur.execute(
                "UPDATE task_runs SET status = 'done', outcome = 'handoff', ended_at = ? WHERE id = ? AND ended_at IS NULL",
                (now, run_id),
            )

    cur.execute(
        """
        UPDATE tasks
        SET status = 'ready',
            assignee = ?,
            session_id = NULL,
            claim_lock = NULL,
            claim_expires = NULL,
            current_run_id = NULL,
            worker_pid = NULL,
            worker_started_at = NULL,
            consecutive_failures = 0,
            last_failure_error = NULL,
            block_kind = NULL,
            block_recurrences = 0
        WHERE id = ?
        """,
        (args.to, args.task_id),
    )

    conn.commit()
    print(f"OK: {args.task_id} ({old_status}/{old_assignee}) -> ready/{args.to}")

if __name__ == "__main__":
    main()
