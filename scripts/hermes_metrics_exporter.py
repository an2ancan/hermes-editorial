#!/usr/bin/env python3
"""Prometheus metrics exporter for Hermes Editorial SQLite databases.

Reads Kanban ticket counts, per-profile/per-model token & cost usage,
candidate_inbox/published counts, and SQLite database sizes strictly read-only.
"""

import argparse
from datetime import datetime, timezone
import glob
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import sqlite3
import sys
import threading
import time

HERMES_HOME = os.environ.get("HERMES_HOME", "/root/.hermes")
EDITORIAL_DB = os.environ.get("EDITORIAL_DB_PATH", "/opt/hermes/data/editorial.db")
KANBAN_DB = os.environ.get(
    "KANBAN_DB_PATH", os.path.join(HERMES_HOME, "kanban/boards/editorial/kanban.db")
)
METRICS_HOST = os.environ.get("METRICS_HOST", "127.0.0.1")
METRICS_PORT = int(os.environ.get("METRICS_PORT", "9108"))
METRICS_CACHE_SEC = float(os.environ.get("METRICS_CACHE_SEC", "25"))

_CACHE_LOCK = threading.Lock()
_CACHED_PAYLOAD = b""
_CACHED_AT = 0.0
_SCRAPE_ERRORS = 0


def escape_label(val: str) -> str:
    return (
        str(val)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
    )


def format_labels(labels: dict[str, str]) -> str:
    if not labels:
        return ""
    parts = [f'{k}="{escape_label(v)}"' for k, v in labels.items()]
    return "{" + ",".join(parts) + "}"


def open_ro(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def collect_kanban_metrics(lines: list[str]) -> int:
    errors = 0
    lines.append("# HELP hermes_kanban_tasks Number of Kanban tasks by status and assignee.")
    lines.append("# TYPE hermes_kanban_tasks gauge")
    lines.append("# HELP hermes_kanban_returns_total Cumulative return or rejection comments by profile.")
    lines.append("# TYPE hermes_kanban_returns_total counter")
    lines.append("# HELP hermes_kanban_rejected_total Cumulative Kanban tasks rejected or closed as duplicate/stale.")
    lines.append("# TYPE hermes_kanban_rejected_total counter")
    if not os.path.exists(KANBAN_DB):
        return errors
    try:
        conn = open_ro(KANBAN_DB)
        rows = conn.execute(
            "SELECT status, COALESCE(NULLIF(assignee, ''), 'unassigned'), COUNT(*) "
            "FROM tasks GROUP BY status, COALESCE(NULLIF(assignee, ''), 'unassigned')"
        ).fetchall()
        for status, assignee, count in rows:
            lbl = format_labels({"status": status or "unknown", "assignee": assignee})
            lines.append(f"hermes_kanban_tasks{lbl} {int(count)}")

        ret_rows = conn.execute(
            """
            SELECT COALESCE(NULLIF(author, ''), 'unknown'), COUNT(*)
            FROM task_comments
            WHERE body LIKE '%Возврат%'
               OR body LIKE '%Требуются правки%'
               OR body LIKE '%REJECT%'
               OR body LIKE '%DUPLICATE%'
            GROUP BY COALESCE(NULLIF(author, ''), 'unknown')
            """
        ).fetchall()
        for author, count in ret_rows:
            lbl = format_labels({"author": author})
            lines.append(f"hermes_kanban_returns_total{lbl} {int(count)}")

        rejected_cnt = conn.execute(
            """
            SELECT COUNT(DISTINCT t.id)
            FROM tasks t
            WHERE t.status = 'done'
              AND (
                  COALESCE(t.assignee, '') != 'queue'
                  OR EXISTS (
                      SELECT 1 FROM task_comments c
                      WHERE c.task_id = t.id
                        AND (
                            c.body LIKE '%REJECT%'
                            OR c.body LIKE '%DUPLICATE%'
                            OR c.body LIKE '%STALE%'
                            OR c.body LIKE '%Отклон%'
                        )
                  )
                  OR COALESCE(t.result, '') LIKE '%[DUPLICATE]%'
              )
            """
        ).fetchone()[0]
        lines.append(f"hermes_kanban_rejected_total {int(rejected_cnt)}")
        conn.close()
    except Exception as exc:
        errors += 1
        print(f"WARN kanban scrape failed: {exc}", file=sys.stderr)
    return errors


def collect_token_metrics(lines: list[str]) -> tuple[int, list[tuple[str, str, int]]]:
    errors = 0
    db_sizes: list[tuple[str, str, int]] = []
    token_rows: list[tuple[str, str, str, int]] = []
    cost_rows: list[tuple[str, str, float]] = []

    state_dbs: list[tuple[str, str]] = []
    root_state = os.path.join(HERMES_HOME, "state.db")
    if os.path.exists(root_state):
        state_dbs.append(("default", root_state))
    for p in sorted(glob.glob(os.path.join(HERMES_HOME, "profiles", "*", "state.db"))):
        prof = os.path.basename(os.path.dirname(p))
        state_dbs.append((prof, p))

    for prof, db_path in state_dbs:
        try:
            db_sizes.append(("state.db", prof, os.path.getsize(db_path)))
        except OSError:
            pass
        try:
            conn = open_ro(db_path)
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_model_usage'"
            ).fetchone()
            if has_tbl:
                rows = conn.execute(
                    """
                    SELECT model,
                           COALESCE(SUM(input_tokens), 0),
                           COALESCE(SUM(output_tokens), 0),
                           COALESCE(SUM(cache_read_tokens), 0),
                           COALESCE(SUM(cache_write_tokens), 0),
                           COALESCE(SUM(reasoning_tokens), 0),
                           COALESCE(SUM(estimated_cost_usd), 0.0)
                    FROM session_model_usage
                    GROUP BY model
                    """
                ).fetchall()
                for model, inp, out, cr, cw, reas, cost in rows:
                    m = model or "unknown"
                    token_rows.append((prof, m, "input", int(inp)))
                    token_rows.append((prof, m, "output", int(out)))
                    token_rows.append((prof, m, "cache_read", int(cr)))
                    token_rows.append((prof, m, "cache_write", int(cw)))
                    token_rows.append((prof, m, "reasoning", int(reas)))
                    cost_rows.append((prof, m, float(cost)))
            conn.close()
        except Exception as exc:
            errors += 1
            print(f"WARN state.db ({prof}) scrape failed: {exc}", file=sys.stderr)

    lines.append("# HELP hermes_tokens_total Cumulative tokens consumed by profile, model, and type.")
    lines.append("# TYPE hermes_tokens_total counter")
    for prof, model, ttype, val in token_rows:
        lbl = format_labels({"profile": prof, "model": model, "token_type": ttype})
        lines.append(f"hermes_tokens_total{lbl} {val}")

    lines.append("# HELP hermes_estimated_cost_usd_total Cumulative estimated USD cost by profile and model.")
    lines.append("# TYPE hermes_estimated_cost_usd_total counter")
    for prof, model, cost in cost_rows:
        lbl = format_labels({"profile": prof, "model": model})
        lines.append(f"hermes_estimated_cost_usd_total{lbl} {cost:.6f}")

    return errors, db_sizes


def _parse_iso_age(raw: str, now_utc: datetime) -> float | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (now_utc - dt).total_seconds())
    except Exception:
        return None


def collect_watcher_metrics(conn: sqlite3.Connection, tables: set[str], lines: list[str]) -> None:
    now_utc = datetime.now(timezone.utc)
    state_map: dict[str, str] = {}
    if "watcher_state" in tables:
        for k, v in conn.execute("SELECT key, value FROM watcher_state"):
            if k and v is not None:
                state_map[k] = str(v)

    lines.append("# HELP hermes_watcher_heartbeat_age_seconds Seconds since last editorial-watcher heartbeat.")
    lines.append("# TYPE hermes_watcher_heartbeat_age_seconds gauge")
    hb_age = _parse_iso_age(state_map.get("last_heartbeat_at", ""), now_utc)
    if hb_age is not None:
        lines.append(f"hermes_watcher_heartbeat_age_seconds {hb_age:.1f}")

    lines.append("# HELP hermes_watcher_last_rss_poll_age_seconds Seconds since last RSS poll.")
    lines.append("# TYPE hermes_watcher_last_rss_poll_age_seconds gauge")
    rss_age = _parse_iso_age(state_map.get("last_rss_poll_at", ""), now_utc)
    if rss_age is not None:
        lines.append(f"hermes_watcher_last_rss_poll_age_seconds {rss_age:.1f}")

    lines.append("# HELP hermes_watcher_last_searxng_poll_age_seconds Seconds since last SearXNG poll.")
    lines.append("# TYPE hermes_watcher_last_searxng_poll_age_seconds gauge")
    sx_age = _parse_iso_age(state_map.get("last_searxng_poll_at", ""), now_utc)
    if sx_age is not None:
        lines.append(f"hermes_watcher_last_searxng_poll_age_seconds {sx_age:.1f}")

    lines.append("# HELP hermes_watcher_backpressure_active Whether watcher normal-batch backpressure is active (0 or 1).")
    lines.append("# TYPE hermes_watcher_backpressure_active gauge")
    bp = 1 if state_map.get("backpressure_active") == "1" else 0
    lines.append(f"hermes_watcher_backpressure_active {bp}")

    lines.append("# HELP hermes_watcher_polls_total Cumulative poll cycles completed by editorial-watcher.")
    lines.append("# TYPE hermes_watcher_polls_total counter")
    lines.append(f'hermes_watcher_polls_total{{kind="rss"}} {int(state_map.get("rss_polls_total", 0) or 0)}')
    lines.append(f'hermes_watcher_polls_total{{kind="searxng"}} {int(state_map.get("searxng_polls_total", 0) or 0)}')

    lines.append("# HELP hermes_watcher_collector_triggers_total Cumulative event-driven collector invocations by outcome.")
    lines.append("# TYPE hermes_watcher_collector_triggers_total counter")
    lines.append(f'hermes_watcher_collector_triggers_total{{outcome="ok"}} {int(state_map.get("collector_triggers_ok_total", 0) or 0)}')
    lines.append(f'hermes_watcher_collector_triggers_total{{outcome="error"}} {int(state_map.get("collector_triggers_error_total", 0) or 0)}')

    lines.append("# HELP hermes_watcher_sources_status Polled RSS sources in healthy (ok) vs backoff state.")
    lines.append("# TYPE hermes_watcher_sources_status gauge")
    if "source_poll_state" in tables:
        ok_cnt, backoff_cnt = conn.execute(
            """
            SELECT COALESCE(SUM(CASE WHEN consecutive_errors = 0 THEN 1 ELSE 0 END), 0),
                   COALESCE(SUM(CASE WHEN backoff_until > datetime('now') THEN 1 ELSE 0 END), 0)
            FROM source_poll_state
            """
        ).fetchone()
        lines.append(f'hermes_watcher_sources_status{{state="ok"}} {int(ok_cnt)}')
        lines.append(f'hermes_watcher_sources_status{{state="backoff"}} {int(backoff_cnt)}')


def collect_editorial_metrics(lines: list[str], db_sizes: list[tuple[str, str, int]]) -> int:
    errors = 0
    if os.path.exists(KANBAN_DB):
        try:
            db_sizes.append(("kanban.db", "editorial", os.path.getsize(KANBAN_DB)))
        except OSError:
            pass
    if os.path.exists(EDITORIAL_DB):
        try:
            db_sizes.append(("editorial.db", "editorial", os.path.getsize(EDITORIAL_DB)))
        except OSError:
            pass

    lines.append("# HELP hermes_inbox_candidates Candidate items in candidate_inbox by status and tier.")
    lines.append("# TYPE hermes_inbox_candidates gauge")
    lines.append("# HELP hermes_editorial_published_total Published Telegram posts by language.")
    lines.append("# TYPE hermes_editorial_published_total counter")
    lines.append("# HELP hermes_editorial_score_avg Average score_total across last 50 scored editorial items.")
    lines.append("# TYPE hermes_editorial_score_avg gauge")

    if not os.path.exists(EDITORIAL_DB):
        return errors

    try:
        conn = open_ro(EDITORIAL_DB)
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "candidate_inbox" in tables:
            rows = conn.execute(
                "SELECT status, tier, COUNT(*) FROM candidate_inbox GROUP BY status, tier"
            ).fetchall()
            for status, tier, cnt in rows:
                lbl = format_labels({"status": status or "unknown", "tier": tier or "normal"})
                lines.append(f"hermes_inbox_candidates{lbl} {int(cnt)}")

        if "editorial_items" in tables:
            ru_cnt, en_cnt = conn.execute(
                """
                SELECT COALESCE(SUM(CASE WHEN telegram_published = 1 THEN 1 ELSE 0 END), 0),
                       COALESCE(SUM(CASE WHEN telegram_published_en = 1 THEN 1 ELSE 0 END), 0)
                FROM editorial_items
                """
            ).fetchone()
            lines.append(f'hermes_editorial_published_total{{lang="ru"}} {int(ru_cnt)}')
            lines.append(f'hermes_editorial_published_total{{lang="en"}} {int(en_cnt)}')

            avg_row = conn.execute(
                """
                SELECT COALESCE(AVG(score_total), 0.0)
                FROM (
                    SELECT score_total
                    FROM editorial_items
                    WHERE score_total IS NOT NULL
                    ORDER BY processed_at DESC
                    LIMIT 50
                )
                """
            ).fetchone()
            avg_score = float(avg_row[0]) if avg_row and avg_row[0] is not None else 0.0
            lines.append(f"hermes_editorial_score_avg {avg_score:.4f}")
        collect_watcher_metrics(conn, tables, lines)
        conn.close()
    except Exception as exc:
        errors += 1
        print(f"WARN editorial.db scrape failed: {exc}", file=sys.stderr)

    return errors


def build_metrics_payload() -> bytes:
    global _SCRAPE_ERRORS
    start = time.monotonic()
    lines: list[str] = []
    errors = 0

    errors += collect_kanban_metrics(lines)
    tok_errs, db_sizes = collect_token_metrics(lines)
    errors += tok_errs
    errors += collect_editorial_metrics(lines, db_sizes)

    lines.append("# HELP hermes_db_size_bytes SQLite database file size in bytes.")
    lines.append("# TYPE hermes_db_size_bytes gauge")
    for db_name, prof, size_b in db_sizes:
        lbl = format_labels({"db": db_name, "profile": prof})
        lines.append(f"hermes_db_size_bytes{lbl} {int(size_b)}")

    _SCRAPE_ERRORS += errors
    duration = time.monotonic() - start
    lines.append("# HELP hermes_exporter_scrape_duration_seconds Time spent collecting Hermes metrics.")
    lines.append("# TYPE hermes_exporter_scrape_duration_seconds gauge")
    lines.append(f"hermes_exporter_scrape_duration_seconds {duration:.6f}")

    lines.append("# HELP hermes_exporter_scrape_errors_total Cumulative SQLite scrape errors.")
    lines.append("# TYPE hermes_exporter_scrape_errors_total counter")
    lines.append(f"hermes_exporter_scrape_errors_total {_SCRAPE_ERRORS}")

    return ("\n".join(lines) + "\n").encode("utf-8")


def get_cached_metrics() -> bytes:
    global _CACHED_PAYLOAD, _CACHED_AT
    now = time.monotonic()
    with _CACHE_LOCK:
        if not _CACHED_PAYLOAD or (now - _CACHED_AT) >= METRICS_CACHE_SEC:
            _CACHED_PAYLOAD = build_metrics_payload()
            _CACHED_AT = time.monotonic()
        return _CACHED_PAYLOAD


class MetricsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/metrics":
            payload = get_cached_metrics()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        elif self.path in ("/healthz", "/"):
            body = b"ok\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        return


def main() -> int:
    parser = argparse.ArgumentParser(description="Prometheus exporter for Hermes Editorial")
    parser.add_argument("--once", action="store_true", help="Print metrics to stdout and exit")
    args = parser.parse_args()

    if args.once:
        sys.stdout.buffer.write(build_metrics_payload())
        return 0

    server = ThreadingHTTPServer((METRICS_HOST, METRICS_PORT), MetricsHandler)
    print(f"hermes_metrics_exporter listening on http://{METRICS_HOST}:{METRICS_PORT}/metrics", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
