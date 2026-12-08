#!/usr/bin/env python3
import argparse
import json
import os
import sqlite3
import time

DB_PATH = "/root/.hermes/kanban/boards/editorial/kanban.db"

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

    row = cur.execute("SELECT id, status, assignee, current_run_id FROM tasks WHERE id = ?", (args.task_id,)).fetchone()
    if not row:
        raise SystemExit(f"Task {args.task_id} not found")

    _, old_status, old_assignee, run_id = row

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
