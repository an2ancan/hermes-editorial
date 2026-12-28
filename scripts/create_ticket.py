#!/usr/bin/env python3
import argparse
from datetime import datetime, timezone
import json
import re
import sqlite3
import time
import uuid

DB_PATH = "/root/.hermes/kanban/boards/editorial/kanban.db"
URL_RE = re.compile(r"https?://[^\s<>\"')]+")
DATE_RE = re.compile(r"(?:Дата публикации|Published|Date)\s*:\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)


def check_freshness(body: str, max_age_hours: int):
    if max_age_hours <= 0:
        return None
    m = DATE_RE.search(body)
    if not m:
        return "missing_publication_date"
    pub_date_str = m.group(1)
    try:
        pub_dt = datetime.strptime(pub_date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return f"invalid_publication_date:{pub_date_str}"

    # Даём запас до конца суток публикации (23:59:59 UTC), чтобы не отсекать свежие статьи без точного часа
    pub_end_of_day = pub_dt.replace(hour=23, minute=59, second=59)
    age_hours = (datetime.now(timezone.utc) - pub_end_of_day).total_seconds() / 3600.0
    if age_hours > max_age_hours:
        return f"older_than_{max_age_hours}h:{pub_date_str}"
    return None


def main():
    parser = argparse.ArgumentParser(description="Create Editorial Kanban Ticket")
    parser.add_argument("--title", required=True, help='Например: "[Score: 8.40] Заголовок на русском"')
    parser.add_argument("--body", required=True, help="Полное тело карточки с URL, датой, резюме и оценками")
    parser.add_argument("--assignee", default="info-summarizer", help="Начальный исполнитель (по умолчанию info-summarizer)")
    parser.add_argument("--status", default="ready", help="Начальный статус (по умолчанию ready)")
    parser.add_argument("--priority", type=int, default=0)
    parser.add_argument("--max-age-hours", type=int, default=72, help="Макс. возраст публикации в часах (0 = отключить)")
    parser.add_argument("--min-score", type=float, default=7.0, help="Минимальный Score для создания тикета (0 = отключить)")
    parser.add_argument("--max-queue", type=int, default=8, help="Макс. размер очереди ready/queue с вытеснением более слабых по Score (0 = отключить)")
    args = parser.parse_args()

    title = args.title.strip()
    body = args.body.strip()
    if not title or not body:
        raise SystemExit("ERROR: title and body must be non-empty")

    stale_reason = check_freshness(body, args.max_age_hours)
    if stale_reason:
        print(json.dumps({
            "status": "SKIPPED_STALE",
            "reason": stale_reason,
            "title": title,
        }, ensure_ascii=False))
        return

    sm = re.search(r"\[Score:\s*([0-9]+(?:\.[0-9]+)?)\]", title, re.IGNORECASE)
    if not sm:
        sm = re.search(r"Score\s*:\s*([0-9]+(?:\.[0-9]+)?)", body, re.IGNORECASE)
    new_score = float(sm.group(1)) if sm else None

    if args.min_score > 0 and new_score is not None and new_score < args.min_score:
        print(json.dumps({
            "status": "SKIPPED_LOW_SCORE",
            "score": new_score,
            "min_score": args.min_score,
            "title": title,
        }, ensure_ascii=False))
        return

    urls = URL_RE.findall(body)
    primary_url = urls[0] if urls else ""

    now = int(time.time())
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    cur = conn.cursor()

    if primary_url:
        dup = cur.execute(
            "SELECT id, status, title FROM tasks WHERE body LIKE ? LIMIT 1",
            (f"%{primary_url}%",),
        ).fetchone()
        if dup:
            conn.close()
            print(json.dumps({
                "status": "SKIPPED_DUPLICATE",
                "existing_id": dup[0],
                "existing_status": dup[1],
                "title": dup[2],
            }, ensure_ascii=False))
            return

    dup_title = cur.execute(
        "SELECT id, status FROM tasks WHERE lower(title) = lower(?) LIMIT 1",
        (title,),
    ).fetchone()
    if dup_title:
        conn.close()
        print(json.dumps({
            "status": "SKIPPED_DUPLICATE",
            "existing_id": dup_title[0],
            "existing_status": dup_title[1],
        }, ensure_ascii=False))
        return

    evicted_info = None
    if args.max_queue > 0:
        queue_rows = cur.execute(
            "SELECT id, title, body, created_at FROM tasks WHERE status = 'ready' AND assignee = 'queue'"
        ).fetchall()
        if len(queue_rows) >= args.max_queue:
            def _row_score(r):
                m = re.search(r"\[Score:\s*([0-9]+(?:\.[0-9]+)?)\]", r[1] or "", re.IGNORECASE)
                if not m:
                    m = re.search(r"Score\s*:\s*([0-9]+(?:\.[0-9]+)?)", r[2] or "", re.IGNORECASE)
                return float(m.group(1)) if m else 0.0

            weakest = min(queue_rows, key=lambda r: (_row_score(r), r[3] or 0))
            weakest_id, weakest_title, _, _ = weakest
            weakest_score = _row_score(weakest)
            if new_score is not None and new_score > weakest_score:
                cols = {c[1] for c in cur.execute("PRAGMA table_info(tasks)")}
                set_parts = ["status = 'done'"]
                if "claim_lock" in cols:
                    set_parts.append("claim_lock = NULL")
                if "claimed_by" in cols:
                    set_parts.append("claimed_by = NULL")
                cur.execute(f"UPDATE tasks SET {', '.join(set_parts)} WHERE id = ?", (weakest_id,))
                reason = f"вытеснено более сильной новостью [Score: {new_score:.2f}] (было {weakest_score:.2f})"
                tables = {r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "task_comments" in tables:
                    cur.execute(
                        "INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?, 'collector', ?, ?)",
                        (weakest_id, f"Отклонено: {reason}", now),
                    )
                if "task_events" in tables:
                    cur.execute(
                        "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, NULL, 'rejected', ?, ?)",
                        (weakest_id, json.dumps({"author": "collector", "reason": reason}, ensure_ascii=False), now),
                    )
                evicted_info = {"id": weakest_id, "score": weakest_score, "title": weakest_title}
            else:
                conn.close()
                print(json.dumps({
                    "status": "SKIPPED_QUEUE_FULL",
                    "queue_count": len(queue_rows),
                    "max_queue": args.max_queue,
                    "min_queue_score": weakest_score,
                    "new_score": new_score,
                    "title": title,
                }, ensure_ascii=False))
                return
        else:
            active_count = cur.execute(
                "SELECT count(*) FROM tasks WHERE status NOT IN ('done', 'archived', 'blocked', 'scheduled')"
            ).fetchone()[0]
            max_active = args.max_queue + 2
            if active_count >= max_active:
                conn.close()
                print(json.dumps({
                    "status": "SKIPPED_PIPELINE_FULL",
                    "active_count": active_count,
                    "max_active": max_active,
                    "title": title,
                }, ensure_ascii=False))
                return

    task_id = f"t_{uuid.uuid4().hex[:8]}"

    cur.execute(
        """
        INSERT INTO tasks (
            id, title, body, assignee, status, priority,
            created_by, created_at, workspace_kind, consecutive_failures,
            goal_mode, block_recurrences
        ) VALUES (?, ?, ?, ?, ?, ?, 'collector', ?, 'scratch', 0, 0, 0)
        """,
        (task_id, title, body, args.assignee, args.status, args.priority, now),
    )

    cur.execute(
        "INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?, 'collector', ?, ?)",
        (task_id, f"Создано collector -> {args.status}/{args.assignee}", now),
    )

    conn.commit()
    conn.close()

    out = {
        "status": "CREATED",
        "id": task_id,
        "board": "editorial",
        "column": args.status,
        "assignee": args.assignee,
        "title": title,
    }
    if evicted_info:
        out["evicted"] = evicted_info
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
