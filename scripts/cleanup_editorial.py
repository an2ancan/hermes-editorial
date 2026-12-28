#!/usr/bin/env python3
import argparse
from datetime import datetime, timezone
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time

BOARDS_DIR = Path("/root/.hermes/kanban/boards")
POSTS_DIR = Path("/opt/hermes/data/posts")
IMAGES_DIR = Path("/opt/hermes/data/images")
RAW_DIR = Path("/opt/hermes/data/raw")
HERMES_ROOT = Path("/root/.hermes")

def parse_ts(val) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val) / 1000.0 if val > 1e11 else float(val)
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            num = float(s)
            return num / 1000.0 if num > 1e11 else num
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None

def cleanup_kanban(cutoff_ts: float, dry_run: bool) -> set[str]:
    all_active: set[str] = set()
    dbs = [p for p in [HERMES_ROOT / "kanban.db", BOARDS_DIR / "editorial/kanban.db"] if p.exists()]
    if not dbs:
        print(f"[SKIP] No kanban.db found under {BOARDS_DIR}")
        return all_active
    for db_path in dbs:
        print(f"--- Board: {db_path.parent.name} ---")
        all_active |= _cleanup_single_db(db_path, cutoff_ts, dry_run)
    return all_active

def _cleanup_single_db(db_path: Path, cutoff_ts: float, dry_run: bool) -> set[str]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    tables = [
        r[0] for r in cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    ]
    task_cols = {r[1] for r in cur.execute("PRAGMA table_info(tasks)").fetchall()}

    rows = cur.execute("SELECT * FROM tasks").fetchall()
    active_ids: set[str] = set()
    to_delete_ids: list[str] = []

    for r in rows:
        tid = r["id"]
        status = (r["status"] or "").lower()
        if status not in ("done", "archived"):
            active_ids.add(tid)
            continue

        ts = None
        for col in ("completed_at", "started_at", "created_at"):
            if col in task_cols:
                ts = parse_ts(r[col])
                if ts is not None:
                    break

        if ts is None or ts <= cutoff_ts:
            to_delete_ids.append(tid)
        else:
            active_ids.add(tid)

    print(f"[KANBAN] Active/recent tasks kept: {len(active_ids)} | Done/archived to delete: {len(to_delete_ids)}")

    if to_delete_ids and not dry_run:
        placeholders = ",".join("?" for _ in to_delete_ids)
        for tbl in tables:
            if tbl == "tasks":
                continue
            cols = {r[1] for r in cur.execute(f"PRAGMA table_info({tbl})").fetchall()}
            if "task_id" in cols:
                cur.execute(f"DELETE FROM {tbl} WHERE task_id IN ({placeholders})", to_delete_ids)

        cur.execute(f"DELETE FROM tasks WHERE id IN ({placeholders})", to_delete_ids)
        conn.commit()
        cur.execute("VACUUM")
        print(f"[KANBAN] Deleted {len(to_delete_ids)} tasks and vacuumed DB.")

    conn.close()
    return active_ids

def cleanup_artifacts(active_ids: set[str], cutoff_ts: float, dry_run: bool):
    removed_files = 0
    freed_bytes = 0

    for folder in (POSTS_DIR, IMAGES_DIR, RAW_DIR):
        if not folder.exists():
            continue
        for f in folder.iterdir():
            if not f.is_file():
                continue
            base_id = f.stem.split("_handoff")[0].split("_article_digest")[0].split("_facts")[0]
            if base_id in active_ids:
                continue
            if f.stat().st_mtime > cutoff_ts:
                continue
            size = f.stat().st_size
            removed_files += 1
            freed_bytes += size
            if not dry_run:
                f.unlink(missing_ok=True)

    # Чистка старых workspaces и логов доски
    ws_dir = BOARDS_DIR / "editorial/workspaces"
    if ws_dir.exists():
        for d in ws_dir.iterdir():
            if d.is_dir() and d.name not in active_ids and d.stat().st_mtime <= cutoff_ts:
                if not dry_run:
                    shutil.rmtree(d, ignore_errors=True)
                removed_files += 1

    logs_dir = BOARDS_DIR / "editorial/logs"
    if logs_dir.exists():
        for f in logs_dir.glob("t_*.log"):
            if f.stem not in active_ids and f.stat().st_mtime <= cutoff_ts:
                size = f.stat().st_size
                removed_files += 1
                freed_bytes += size
                if not dry_run:
                    f.unlink(missing_ok=True)

    print(f"[ARTIFACTS] Orphaned files/workspaces {'to remove' if dry_run else 'removed'}: {removed_files} ({freed_bytes / 1024:.1f} KB)")

def cleanup_dumps(cutoff_ts: float, dry_run: bool):
    removed = 0
    freed_bytes = 0

    for dump in HERMES_ROOT.glob("**/sessions/request_dump_*.json"):
        if dump.is_file() and dump.stat().st_mtime <= cutoff_ts:
            size = dump.stat().st_size
            removed += 1
            freed_bytes += size
            if not dry_run:
                dump.unlink(missing_ok=True)

    for tmp_item in Path("/tmp").glob("hermes*"):
        if tmp_item.is_file() and tmp_item.stat().st_mtime <= cutoff_ts:
            size = tmp_item.stat().st_size
            removed += 1
            freed_bytes += size
            if not dry_run:
                tmp_item.unlink(missing_ok=True)

    print(f"[DUMPS/TMP] Old session dumps {'to remove' if dry_run else 'removed'}: {removed} ({freed_bytes / 1024 / 1024:.2f} MB)")

def _parse_docker_ts(raw: str) -> float | None:
    s = raw.strip()
    if not s:
        return None
    s = re.sub(r"\.\d+(?=[Z+\-])", "", s).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def cleanup_sandboxes(sandbox_hours: float, dry_run: bool):
    if sandbox_hours <= 0 or not shutil.which("docker"):
        return
    cutoff_ts = time.time() - sandbox_hours * 3600.0
    proc = subprocess.run(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            "ancestor=nousresearch/hermes-sandbox:desktop",
            "--format",
            "{{.ID}}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        print(f"[SANDBOX] WARN docker ps failed: {proc.stderr.strip()}")
        return

    cids = [c.strip() for c in proc.stdout.splitlines() if c.strip()]
    stale_ids: list[str] = []
    for cid in cids:
        insp = subprocess.run(
            ["docker", "inspect", "--format", "{{.Created}}", cid],
            capture_output=True,
            text=True,
            check=False,
        )
        if insp.returncode != 0:
            continue
        ts = _parse_docker_ts(insp.stdout)
        if ts is not None and ts <= cutoff_ts:
            stale_ids.append(cid)

    print(
        f"[SANDBOX] Total desktop sandboxes: {len(cids)} | "
        f"Older than {sandbox_hours:g}h {'to remove' if dry_run else 'removing'}: {len(stale_ids)}"
    )
    if not dry_run:
        for cid in stale_ids:
            subprocess.run(["docker", "rm", "-f", cid], capture_output=True, check=False)
        subprocess.run(["docker", "image", "prune", "-f"], capture_output=True, check=False)


def cleanup_journal(journal_size: str, dry_run: bool):
    if not journal_size or not shutil.which("journalctl"):
        return
    if dry_run:
        usage = subprocess.run(
            ["journalctl", "--disk-usage"], capture_output=True, text=True, check=False
        )
        info = usage.stdout.strip() or "unknown"
        print(f"[JOURNAL] {info} | Would vacuum to {journal_size}")
        return
    proc = subprocess.run(
        ["journalctl", f"--vacuum-size={journal_size}"],
        capture_output=True,
        text=True,
        check=False,
    )
    msg = (proc.stdout or proc.stderr).strip().splitlines()
    print(f"[JOURNAL] Vacuumed to {journal_size}: {msg[-1] if msg else 'done'}")


def cleanup_state_dbs(state_days: float, dry_run: bool):
    if state_days <= 0:
        return
    cutoff_ts = time.time() - state_days * 86400.0
    dbs = [HERMES_ROOT / "state.db"] + sorted(
        (HERMES_ROOT / "profiles").glob("*/state.db")
    )
    dbs = [p for p in dbs if p.exists()]
    if not dbs:
        return

    total_msgs = 0
    for db_path in dbs:
        label = "default" if db_path.parent == HERMES_ROOT else db_path.parent.name
        size_before = db_path.stat().st_size
        try:
            if dry_run:
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30.0)
            else:
                conn = sqlite3.connect(str(db_path), timeout=30.0)
            conn.execute("PRAGMA busy_timeout = 30000")
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'"
            ).fetchone()
            if not has_tbl:
                conn.close()
                continue

            where_sql = (
                "session_id IN ("
                "SELECT id FROM sessions "
                "WHERE COALESCE(ended_at, last_activity_at, started_at) < ? "
                "AND COALESCE(pinned, 0) = 0)"
            )
            cnt = conn.execute(
                f"SELECT COUNT(*) FROM messages WHERE {where_sql}", (cutoff_ts,)
            ).fetchone()[0]
            total_msgs += cnt

            if cnt > 0 and not dry_run:
                conn.execute(f"DELETE FROM messages WHERE {where_sql}", (cutoff_ts,))
                conn.commit()
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("VACUUM")
                conn.close()
                size_after = db_path.stat().st_size
                print(
                    f"[STATE_DB:{label}] Deleted {cnt} old messages "
                    f"({size_before / 1048576:.1f} MB -> {size_after / 1048576:.1f} MB)"
                )
            else:
                conn.close()
                if cnt > 0:
                    print(
                        f"[STATE_DB:{label}] Old messages to delete: {cnt} "
                        f"(current size: {size_before / 1048576:.1f} MB)"
                    )
        except Exception as exc:
            print(f"[STATE_DB:{label}] WARN failed: {exc}")

    print(
        f"[STATE_DB] Total messages older than {state_days:g}d "
        f"{'to delete' if dry_run else 'deleted'}: {total_msgs}"
    )


def cleanup_cache(cache_days: float, dry_run: bool):
    if cache_days <= 0:
        return
    cache_dir = HERMES_ROOT / "cache"
    if not cache_dir.is_dir():
        return
    cutoff_ts = time.time() - cache_days * 86400.0
    removed = 0
    freed_bytes = 0
    for f in cache_dir.rglob("*"):
        if not f.is_file():
            continue
        try:
            st = f.stat()
        except OSError:
            continue
        if st.st_mtime <= cutoff_ts:
            removed += 1
            freed_bytes += st.st_size
            if not dry_run:
                f.unlink(missing_ok=True)
    print(
        f"[CACHE] Files older than {cache_days:g}d "
        f"{'to remove' if dry_run else 'removed'}: {removed} ({freed_bytes / 1048576:.2f} MB)"
    )


def main():
    parser = argparse.ArgumentParser(description="Cleanup old Hermes editorial tasks, sandboxes, logs, cache, and state transcripts.")
    parser.add_argument("--days", type=float, default=1.0, help="Delete done/archived tasks older than N days (default: 1.0, supports fractions like 0.5 or 0)")
    parser.add_argument("--sandbox-hours", type=float, default=24.0, help="Remove desktop sandbox containers older than N hours (0 = skip)")
    parser.add_argument("--journal-size", default="200M", help="Vacuum systemd journal to size (empty string = skip)")
    parser.add_argument("--state-days", type=float, default=14.0, help="Delete message transcripts in state.db for sessions older than N days (0 = skip)")
    parser.add_argument("--cache-days", type=float, default=7.0, help="Delete Hermes cache files older than N days (0 = skip)")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be deleted without making changes")
    args = parser.parse_args()

    cutoff_ts = time.time() - args.days * 86400
    mode = "DRY-RUN" if args.dry_run else "EXECUTE"
    print(f"=== Editorial Cleanup ({mode}, older than {args.days} days) ===")

    active_ids = cleanup_kanban(cutoff_ts, args.dry_run)
    cleanup_artifacts(active_ids, cutoff_ts, args.dry_run)
    cleanup_dumps(cutoff_ts, args.dry_run)
    cleanup_sandboxes(args.sandbox_hours, args.dry_run)
    cleanup_state_dbs(args.state_days, args.dry_run)
    cleanup_cache(args.cache_days, args.dry_run)
    cleanup_journal(args.journal_size, args.dry_run)

if __name__ == "__main__":
    main()
