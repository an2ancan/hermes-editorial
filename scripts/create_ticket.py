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
    parser.add_argument("--min-score", type=float, default=8.2, help="Минимальный Score для создания тикета (0 = отключить)")
    parser.add_argument("--max-queue", type=int, default=5, help="Макс. размер очереди ready/queue (0 = отключить)")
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

    if args.min_score > 0:
        sm = re.search(r"\[Score:\s*([0-9]+(?:\.[0-9]+)?)\]", title, re.IGNORECASE)
        if not sm:
            sm = re.search(r"Score\s*:\s*([0-9]+(?:\.[0-9]+)?)", body, re.IGNORECASE)
        if sm and float(sm.group(1)) < args.min_score:
            print(json.dumps({
                "status": "SKIPPED_LOW_SCORE",
                "score": float(sm.group(1)),
                "min_score": args.min_score,
                "title": title,
            }, ensure_ascii=False))
            return

    urls = URL_RE.findall(body)
    primary_url = urls[0] if urls else ""

    now = int(time.time())
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    cur = conn.cursor()

    if args.max_queue > 0:
        queue_count = cur.execute(
            "SELECT count(*) FROM tasks WHERE status = 'ready' AND assignee = 'queue'"
        ).fetchone()[0]
        if queue_count >= args.max_queue:
            conn.close()
            print(json.dumps({
                "status": "SKIPPED_QUEUE_FULL",
                "queue_count": queue_count,
                "max_queue": args.max_queue,
                "title": title,
            }, ensure_ascii=False))
            return
        active_count = cur.execute(
            "SELECT count(*) FROM tasks WHERE status NOT IN ('done', 'archived')"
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

    print(json.dumps({
        "status": "CREATED",
        "id": task_id,
        "board": "editorial",
        "column": args.status,
        "assignee": args.assignee,
        "title": title,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
