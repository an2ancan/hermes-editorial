#!/usr/bin/env python3
"""Background news watcher for Hermes Editorial.

Polls RSS/Atom feeds (using ETag/If-Modified-Since) and non-RSS/search sources
(via local SearXNG) with zero LLM tokens, stores deduplicated candidates in
`candidate_inbox`, and triggers `hermes -p collector` on an event-driven schedule
with debounce and Kanban queue backpressure.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
import fcntl
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

EDITORIAL_DB = os.environ.get("EDITORIAL_DB_PATH", "/opt/hermes/data/editorial.db")
KANBAN_DB = os.environ.get(
    "KANBAN_DB_PATH", "/root/.hermes/kanban/boards/editorial/kanban.db"
)
SEARXNG_URL = os.environ.get("SEARXNG_URL", "http://127.0.0.1:8888").rstrip("/")
HERMES_BIN = os.environ.get("HERMES_BIN", "/root/.local/bin/hermes")

RSS_INTERVAL_SEC = int(os.environ.get("WATCHER_RSS_INTERVAL_SEC", "900"))
SEARXNG_INTERVAL_SEC = int(os.environ.get("WATCHER_SEARXNG_INTERVAL_SEC", "3600"))
SEARXNG_BATCH_SIZE = int(os.environ.get("WATCHER_SEARXNG_BATCH_SIZE", "12"))
TICK_SEC = int(os.environ.get("WATCHER_TICK_SEC", "60"))
BREAKING_DEBOUNCE_SEC = int(os.environ.get("WATCHER_BREAKING_DEBOUNCE_SEC", "600"))
NORMAL_BATCH_MIN = int(os.environ.get("WATCHER_NORMAL_BATCH_MIN", "6"))
NORMAL_MAX_WAIT_SEC = int(os.environ.get("WATCHER_NORMAL_MAX_WAIT_SEC", "10800"))
QUEUE_BACKPRESSURE = int(os.environ.get("WATCHER_QUEUE_BACKPRESSURE", "6"))
PIPELINE_BACKPRESSURE = int(os.environ.get("WATCHER_PIPELINE_BACKPRESSURE", "10"))
COLLECTOR_COOLDOWN_SEC = int(os.environ.get("WATCHER_COLLECTOR_COOLDOWN_SEC", "1800"))
COLLECTOR_TIMEOUT_SEC = int(os.environ.get("WATCHER_COLLECTOR_TIMEOUT_SEC", "900"))
MAX_AGE_HOURS = int(os.environ.get("WATCHER_MAX_AGE_HOURS", "72"))
DISPATCH_LIMIT = int(os.environ.get("WATCHER_DISPATCH_LIMIT", "20"))

BREAKING_CATEGORIES = {
    "ai_us",
    "ai_cn",
    "ai_eu",
    "robotics_us",
    "robotics_eu",
    "robotics_cn",
    "space",
}
BREAKING_MAX_AGE_HOURS = 18

STOP_PATTERNS = re.compile(
    r"\b(webinar|hiring|careers|job opening|podcast|newsletter|weekly roundup|"
    r"digest|sponsored|partner content|press release|join us at|register now|"
    r"ваканси|вебинар|подкаст|дайджест|мероприяти|конференци)\b",
    re.IGNORECASE,
)
FOLLOWUP_RE = re.compile(
    r"\b(open[- ]weights|open[- ]source|github|code released|weights released|"
    r"launch|landing|flight \d+|v\d+|part 2|update|benchmark|открыл[аи]? веса|код)\b",
    re.IGNORECASE,
)
ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})", re.IGNORECASE)
URL_RE = re.compile(r"https?://[^\s<>\"')]+")
RSS_URL_HINTS = ("rss", "feed", "atom", ".xml", "export.arxiv.org")
SEARXNG_SITE_RE = re.compile(r"\bsite:([a-z0-9.-]+)(?:/[^\s()\"']*)?", re.IGNORECASE)
SEARXNG_HYBRID_FALLBACK_RE = re.compile(r'\bOR\s+(?:\(|")', re.IGNORECASE)
SEARXNG_BLOCKED_DOMAINS = (
    "wikipedia.org",
    "reddit.com",
    "linkedin.com",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "pinterest.com",
    "quora.com",
)

USER_AGENT = "Mozilla/5.0 (compatible; HermesEditorialWatcher/1.0)"
_STOP_REQUESTED = False
_LAST_BACKPRESSURE_LOG: tuple[tuple[int, int] | None, float] = (None, 0.0)


def _handle_signal(signum, _frame):
    global _STOP_REQUESTED
    _STOP_REQUESTED = True
    log(f"Received signal {signum}, shutting down after current step...")


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] [watcher] {msg}", flush=True)


def is_valid_http_url(u: str) -> bool:
    try:
        p = urlparse(u.strip())
        return p.scheme in ("http", "https") and bool(p.netloc) and "." in p.netloc
    except Exception:
        return False


def norm_url(u: str) -> str:
    u = u.strip()
    m = ARXIV_RE.search(u)
    if m:
        return f"arxiv:{m.group(1)}"
    try:
        p = urlparse(u)
        host = p.netloc.lower().removeprefix("www.")
        path = p.path.rstrip("/")
        return urlunparse(("", host, path, "", "", ""))
    except Exception:
        return u.lower().rstrip("/")


def norm_title(t: str) -> str:
    t = re.sub(r"^\[Score:[^\]]+\]\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"[^a-zA-Zа-яА-Я0-9\s]", " ", t.lower())
    return re.sub(r"\s+", " ", t).strip()


def is_similar_title(nt: str, known_titles: list[str], threshold: float = 0.85) -> bool:
    if len(nt) < 15 or FOLLOWUP_RE.search(nt):
        return False
    for kt in known_titles:
        if abs(len(nt) - len(kt)) > max(len(nt), len(kt)) * 0.35:
            continue
        if SequenceMatcher(None, nt, kt).ratio() >= threshold:
            return True
    return False


def connect_db() -> sqlite3.Connection:
    conn = sqlite3.connect(EDITORIAL_DB, timeout=30.0)
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS candidate_inbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            norm_url TEXT NOT NULL UNIQUE,
            url TEXT NOT NULL,
            title TEXT NOT NULL,
            norm_title TEXT NOT NULL,
            source_name TEXT NOT NULL,
            category TEXT NOT NULL,
            summary TEXT DEFAULT '',
            published_at TEXT,
            tier TEXT NOT NULL DEFAULT 'normal',
            status TEXT NOT NULL DEFAULT 'pending',
            discovered_at TEXT NOT NULL DEFAULT (datetime('now')),
            dispatched_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_candidate_inbox_status_tier
            ON candidate_inbox(status, tier, discovered_at);
        CREATE TABLE IF NOT EXISTS source_poll_state (
            source_id INTEGER PRIMARY KEY,
            etag TEXT,
            last_modified TEXT,
            last_polled_at TEXT,
            consecutive_errors INTEGER NOT NULL DEFAULT 0,
            backoff_until TEXT
        );
        CREATE TABLE IF NOT EXISTS watcher_state (
            key TEXT PRIMARY KEY,
            value TEXT,
            updated_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS collector_rr_state (
            cursor_key TEXT PRIMARY KEY,
            offset INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT DEFAULT (datetime('now'))
        );
        """
    )
    conn.commit()


def load_known_state(conn: sqlite3.Connection) -> tuple[set[str], list[str]]:
    known_urls: set[str] = set()
    known_titles: list[str] = []

    for (val,) in conn.execute("SELECT source_value FROM item_sources"):
        if val:
            known_urls.add(norm_url(val))
    for (title,) in conn.execute(
        "SELECT title FROM editorial_items WHERE processed_at >= datetime('now', '-30 days')"
    ):
        if title:
            nt = norm_title(title)
            if len(nt) > 12:
                known_titles.append(nt)

    for nu, nt in conn.execute(
        "SELECT norm_url, norm_title FROM candidate_inbox "
        "WHERE discovered_at >= datetime('now', '-14 days')"
    ):
        if nu:
            known_urls.add(nu)
        if nt and len(nt) > 12:
            known_titles.append(nt)

    if os.path.exists(KANBAN_DB):
        try:
            kconn = sqlite3.connect(f"file:{KANBAN_DB}?mode=ro", uri=True, timeout=10.0)
            for title, body in kconn.execute("SELECT title, body FROM tasks"):
                if title:
                    nt = norm_title(title)
                    if len(nt) > 12:
                        known_titles.append(nt)
                if body:
                    for u in URL_RE.findall(body):
                        known_urls.add(norm_url(u))
            kconn.close()
        except Exception as exc:
            log(f"WARN kanban.db read failed: {exc}")

    return known_urls, known_titles


def parse_pub_datetime(raw: str) -> datetime | None:
    if not raw:
        return None
    dt = None
    try:
        dt = parsedate_to_datetime(raw)
    except Exception:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except Exception:
            return None
    if dt is not None and dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def classify_tier(category: str, dt: datetime | None, now: datetime) -> str:
    if category not in BREAKING_CATEGORIES:
        return "normal"
    if dt is None:
        return "breaking"
    age_hours = (now - dt).total_seconds() / 3600.0
    return "breaking" if age_hours <= BREAKING_MAX_AGE_HOURS else "normal"


def fetch_rss_source(
    src: tuple[int, str, str, str],
    poll_meta: tuple[str | None, str | None, int],
    cutoff: datetime,
    now: datetime,
) -> dict:
    sid, name, url, cat = src
    etag, last_mod, _ = poll_meta
    headers = {"User-Agent": USER_AGENT}
    if etag:
        headers["If-None-Match"] = etag
    if last_mod:
        headers["If-Modified-Since"] = last_mod

    try:
        req = Request(url, headers=headers)
        with urlopen(req, timeout=12) as resp:
            raw = resp.read(4_194_304)
            new_etag = resp.headers.get("ETag")
            new_lm = resp.headers.get("Last-Modified")

        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            fixed = re.sub(rb'"(xmlns[:=])', rb'" \1', raw)
            root = ET.fromstring(fixed)
        entries = root.findall(".//item") or root.findall(
            ".//{http://www.w3.org/2005/Atom}entry"
        )
        items = []
        for el in entries[:15]:
            title = (
                el.findtext("title")
                or el.findtext("{http://www.w3.org/2005/Atom}title")
                or ""
            ).strip()
            title = re.sub(r"\s+", " ", title)
            if not title or STOP_PATTERNS.search(title):
                continue

            link = (el.findtext("link") or "").strip()
            if not link:
                link_el = el.find("{http://www.w3.org/2005/Atom}link[@rel='alternate']")
                if link_el is None:
                    link_el = el.find("{http://www.w3.org/2005/Atom}link")
                if link_el is not None:
                    link = (link_el.attrib.get("href") or "").strip()
            if not is_valid_http_url(link):
                continue

            pub = (
                el.findtext("pubDate")
                or el.findtext("published")
                or el.findtext("updated")
                or el.findtext("{http://www.w3.org/2005/Atom}published")
                or el.findtext("{http://www.w3.org/2005/Atom}updated")
                or el.findtext("{http://purl.org/dc/elements/1.1/}date")
                or ""
            ).strip()
            dt = parse_pub_datetime(pub)
            if dt is not None and dt < cutoff:
                continue
            pub_str = dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M") if dt else "no-date"

            desc = (
                el.findtext("description")
                or el.findtext("summary")
                or el.findtext("{http://www.w3.org/2005/Atom}summary")
                or ""
            )
            desc = re.sub(r"<[^>]+>", " ", desc)
            desc = re.sub(r"\s+", " ", desc).strip()[:240]
            if STOP_PATTERNS.search(desc):
                continue

            items.append(
                {
                    "url": link,
                    "norm_url": norm_url(link),
                    "title": title,
                    "norm_title": norm_title(title),
                    "source_name": name,
                    "category": cat,
                    "summary": desc,
                    "published_at": pub_str,
                    "tier": classify_tier(cat, dt, now),
                }
            )
        return {
            "sid": sid,
            "ok": True,
            "not_modified": False,
            "etag": new_etag,
            "last_modified": new_lm,
            "items": items,
            "err": None,
        }
    except HTTPError as exc:
        if exc.code == 304:
            return {
                "sid": sid,
                "ok": True,
                "not_modified": True,
                "etag": etag,
                "last_modified": last_mod,
                "items": [],
                "err": None,
            }
        return {"sid": sid, "ok": False, "items": [], "err": f"HTTP {exc.code}"}
    except Exception as exc:
        return {"sid": sid, "ok": False, "items": [], "err": str(exc)}


def build_searxng_query(url: str) -> str:
    if url.startswith("search:"):
        return url[len("search:") :].strip()
    p = urlparse(url)
    host = p.netloc.lower().removeprefix("www.")
    path = p.path.rstrip("/")
    return f"site:{host}{path}"


def _host_matches(host: str, domain: str) -> bool:
    h = host.lower().removeprefix("www.").rstrip(".")
    d = domain.lower().removeprefix("www.").rstrip(".")
    return h == d or h.endswith("." + d)


def extract_required_searxng_hosts(query: str) -> set[str] | None:
    sites = {m.lower().removeprefix("www.").rstrip(".") for m in SEARXNG_SITE_RE.findall(query)}
    if not sites:
        return None
    stripped = query.strip()
    if stripped.startswith("(") and stripped.endswith(")"):
        branches = [b.strip() for b in re.split(r"\bOR\b", stripped[1:-1], flags=re.IGNORECASE)]
        if branches and all(b.lower().startswith("site:") for b in branches):
            return sites
    # Check top-level (depth-0) `OR (` or `OR "` fallbacks, ignoring parens like `(a OR "b c")`.
    top_level_chars = []
    depth = 0
    for ch in query:
        if ch == "(":
            if depth == 0:
                top_level_chars.append("(")
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            top_level_chars.append(ch)
    if SEARXNG_HYBRID_FALLBACK_RE.search("".join(top_level_chars)):
        return None
    return sites


def is_allowed_searxng_url(link: str, required_hosts: set[str] | None) -> bool:
    host = urlparse(link).netloc.lower().split(":")[0]
    if not host:
        return False
    if any(_host_matches(host, blocked) for blocked in SEARXNG_BLOCKED_DOMAINS):
        return False
    if required_hosts is not None:
        return any(_host_matches(host, allowed) for allowed in required_hosts)
    return True


def fetch_searxng_source(
    src: tuple[int, str, str, str], cutoff: datetime, now: datetime
) -> dict:
    sid, name, url, cat = src
    query = build_searxng_query(url)
    required_hosts = extract_required_searxng_hosts(query)
    if required_hosts is not None:
        # `bing` returns 0 results with `time_range=week`, and `bing news` fails to parse `site:` queries.
        params = {"q": query, "format": "json", "engines": "bing"}
    else:
        params = {"q": query, "format": "json", "categories": "news", "engines": "bing news", "time_range": "week"}
    qs = urlencode(params)
    endpoint = f"{SEARXNG_URL}/search?{qs}"

    try:
        req = Request(endpoint, headers={"User-Agent": USER_AGENT})
        with urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        results = payload.get("results") or []
        items = []
        for r in results[:8]:
            link = (r.get("url") or "").strip()
            title = re.sub(r"\s+", " ", (r.get("title") or "").strip())
            desc = re.sub(r"\s+", " ", (r.get("content") or "").strip())[:240]
            if not is_valid_http_url(link) or not title:
                continue
            if not is_allowed_searxng_url(link, required_hosts):
                continue
            if STOP_PATTERNS.search(title) or STOP_PATTERNS.search(desc):
                continue

            pub_raw = (r.get("publishedDate") or "").strip()
            dt = parse_pub_datetime(pub_raw)
            if dt is not None and dt < cutoff:
                continue
            pub_str = dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M") if dt else "no-date"

            items.append(
                {
                    "url": link,
                    "norm_url": norm_url(link),
                    "title": title,
                    "norm_title": norm_title(title),
                    "source_name": name,
                    "category": cat,
                    "summary": desc,
                    "published_at": pub_str,
                    "tier": classify_tier(cat, dt, now),
                }
            )
        return {"sid": sid, "ok": True, "items": items, "err": None}
    except Exception as exc:
        return {"sid": sid, "ok": False, "items": [], "err": str(exc)}


def update_poll_state(conn: sqlite3.Connection, res: dict, prev_errors: int) -> None:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if res["ok"]:
        conn.execute(
            """
            INSERT INTO source_poll_state (source_id, etag, last_modified, last_polled_at, consecutive_errors, backoff_until)
            VALUES (?, ?, ?, ?, 0, NULL)
            ON CONFLICT(source_id) DO UPDATE SET
                etag = COALESCE(excluded.etag, source_poll_state.etag),
                last_modified = COALESCE(excluded.last_modified, source_poll_state.last_modified),
                last_polled_at = excluded.last_polled_at,
                consecutive_errors = 0,
                backoff_until = NULL
            """,
            (res["sid"], res.get("etag"), res.get("last_modified"), now_iso),
        )
    else:
        errs = prev_errors + 1
        delay_sec = min(21600, 300 * (2 ** (errs - 1)))
        backoff_dt = (datetime.now(timezone.utc) + timedelta(seconds=delay_sec)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        conn.execute(
            """
            INSERT INTO source_poll_state (source_id, last_polled_at, consecutive_errors, backoff_until)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source_id) DO UPDATE SET
                last_polled_at = excluded.last_polled_at,
                consecutive_errors = excluded.consecutive_errors,
                backoff_until = excluded.backoff_until
            """,
            (res["sid"], now_iso, errs, backoff_dt),
        )


def insert_candidates(
    conn: sqlite3.Connection,
    candidates: list[dict],
    known_urls: set[str],
    known_titles: list[str],
) -> tuple[int, int]:
    inserted = 0
    breaking_inserted = 0
    for item in candidates:
        nu = item["norm_url"]
        nt = item["norm_title"]
        if not nu or nu in known_urls:
            continue
        if is_similar_title(nt, known_titles):
            continue
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO candidate_inbox
                (norm_url, url, title, norm_title, source_name, category, summary, published_at, tier, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
            """,
            (
                nu,
                item["url"],
                item["title"],
                nt,
                item["source_name"],
                item["category"],
                item["summary"],
                item["published_at"],
                item["tier"],
            ),
        )
        known_urls.add(nu)
        if len(nt) > 12:
            known_titles.append(nt)
        if cur.rowcount > 0:
            inserted += 1
            if item["tier"] == "breaking":
                breaking_inserted += 1
    conn.commit()
    return inserted, breaking_inserted


def poll_rss_batch(conn: sqlite3.Connection, now: datetime) -> tuple[int, int]:
    rows = conn.execute(
        "SELECT id, name, url, category FROM editorial_sources WHERE is_active = 1 ORDER BY id ASC"
    ).fetchall()
    rss_sources = [
        s
        for s in rows
        if not s[2].startswith("search:")
        and any(k in s[2].lower() for k in RSS_URL_HINTS)
    ]

    state_map: dict[int, tuple[str | None, str | None, int, str | None]] = {}
    for sid, etag, lm, errs, backoff in conn.execute(
        "SELECT source_id, etag, last_modified, consecutive_errors, backoff_until FROM source_poll_state"
    ):
        state_map[sid] = (etag, lm, errs or 0, backoff)

    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    due_sources = []
    for s in rss_sources:
        st = state_map.get(s[0])
        if st and st[3] and st[3] > now_str:
            continue
        due_sources.append(s)

    if not due_sources:
        return 0, 0

    cutoff = now - timedelta(hours=MAX_AGE_HOURS)
    known_urls, known_titles = load_known_state(conn)

    all_items: list[dict] = []
    not_modified = 0
    errors = 0
    with ThreadPoolExecutor(max_workers=10) as pool:
        futs = []
        for s in due_sources:
            st = state_map.get(s[0], (None, None, 0, None))
            futs.append(pool.submit(fetch_rss_source, s, (st[0], st[1], st[2]), cutoff, now))
        for fut in as_completed(futs):
            res = fut.result()
            prev_err = state_map.get(res["sid"], (None, None, 0, None))[2]
            update_poll_state(conn, res, prev_err)
            if res["ok"]:
                if res["not_modified"]:
                    not_modified += 1
                else:
                    all_items.extend(res["items"])
            else:
                errors += 1

    # Prioritize primary categories before aggregators when deduplicating within batch
    all_items.sort(key=lambda x: (0 if x["category"] in BREAKING_CATEGORIES else 1, x["published_at"]))
    inserted, breaking = insert_candidates(conn, all_items, known_urls, known_titles)
    set_watcher_ts(conn, "last_rss_poll_at", datetime.now(timezone.utc))
    set_watcher_kv(conn, "last_rss_inserted", str(inserted))
    set_watcher_kv(conn, "last_rss_errors", str(errors))
    inc_watcher_counter(conn, "rss_polls_total")
    log(
        f"RSS poll: feeds={len(due_sources)} 304={not_modified} errors={errors} "
        f"raw={len(all_items)} inserted={inserted} breaking={breaking}"
    )
    return inserted, breaking


def take_round_robin(conn: sqlite3.Connection, items: list, count: int, cursor_key: str) -> list:
    total = len(items)
    if total == 0 or count <= 0:
        return []
    count = min(count, total)
    row = conn.execute(
        "SELECT offset FROM collector_rr_state WHERE cursor_key = ?", (cursor_key,)
    ).fetchone()
    start = (row[0] % total) if row else 0
    picked = [items[(start + i) % total] for i in range(count)]
    next_offset = (start + count) % total
    conn.execute(
        """
        INSERT INTO collector_rr_state (cursor_key, offset, updated_at)
        VALUES (?, ?, datetime('now'))
        ON CONFLICT(cursor_key) DO UPDATE SET
            offset = excluded.offset,
            updated_at = datetime('now')
        """,
        (cursor_key, next_offset),
    )
    conn.commit()
    return picked


def poll_searxng_batch(conn: sqlite3.Connection, now: datetime) -> tuple[int, int]:
    rows = conn.execute(
        "SELECT id, name, url, category FROM editorial_sources WHERE is_active = 1 ORDER BY id ASC"
    ).fetchall()
    non_rss = [
        s
        for s in rows
        if s[2].startswith("search:")
        or not any(k in s[2].lower() for k in RSS_URL_HINTS)
    ]
    batch = take_round_robin(conn, non_rss, SEARXNG_BATCH_SIZE, "watcher_searxng_sources")
    if not batch:
        return 0, 0

    cutoff = now - timedelta(hours=MAX_AGE_HOURS)
    known_urls, known_titles = load_known_state(conn)
    all_items: list[dict] = []
    errors = 0
    for idx, src in enumerate(batch):
        if _STOP_REQUESTED:
            break
        res = fetch_searxng_source(src, cutoff, now)
        if res["ok"]:
            all_items.extend(res["items"])
        else:
            errors += 1
        if idx + 1 < len(batch):
            time.sleep(1.0)

    all_items.sort(key=lambda x: (0 if x["category"] in BREAKING_CATEGORIES else 1, x["published_at"]))
    inserted, breaking = insert_candidates(conn, all_items, known_urls, known_titles)
    set_watcher_ts(conn, "last_searxng_poll_at", datetime.now(timezone.utc))
    set_watcher_kv(conn, "last_searxng_inserted", str(inserted))
    set_watcher_kv(conn, "last_searxng_errors", str(errors))
    inc_watcher_counter(conn, "searxng_polls_total")
    log(
        f"SearXNG poll: batch={len(batch)}/{len(non_rss)} errors={errors} "
        f"raw={len(all_items)} inserted={inserted} breaking={breaking}"
    )
    return inserted, breaking


def expire_old_pending(conn: sqlite3.Connection) -> int:
    cur = conn.execute(
        """
        UPDATE candidate_inbox
        SET status = 'expired'
        WHERE status = 'pending'
          AND discovered_at < datetime('now', ?)
        """,
        (f"-{MAX_AGE_HOURS} hours",),
    )
    conn.commit()
    return cur.rowcount


def get_watcher_ts(conn: sqlite3.Connection, key: str) -> datetime | None:
    row = conn.execute("SELECT value FROM watcher_state WHERE key = ?", (key,)).fetchone()
    if not row or not row[0]:
        return None
    try:
        dt = datetime.fromisoformat(row[0])
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def set_watcher_kv(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO watcher_state (key, value, updated_at)
        VALUES (?, ?, datetime('now'))
        ON CONFLICT(key) DO UPDATE SET
            value = excluded.value,
            updated_at = datetime('now')
        """,
        (key, value),
    )
    conn.commit()


def inc_watcher_counter(conn: sqlite3.Connection, key: str, delta: int = 1) -> None:
    conn.execute(
        """
        INSERT INTO watcher_state (key, value, updated_at)
        VALUES (?, ?, datetime('now'))
        ON CONFLICT(key) DO UPDATE SET
            value = CAST(COALESCE(NULLIF(watcher_state.value, ''), '0') AS INTEGER) + ?,
            updated_at = datetime('now')
        """,
        (key, str(delta), delta),
    )
    conn.commit()


def set_watcher_ts(conn: sqlite3.Connection, key: str, dt: datetime) -> None:
    set_watcher_kv(conn, key, dt.astimezone(timezone.utc).isoformat())


def get_queue_depth() -> int:
    if not os.path.exists(KANBAN_DB):
        return 0
    try:
        kconn = sqlite3.connect(f"file:{KANBAN_DB}?mode=ro", uri=True, timeout=10.0)
        count = kconn.execute(
            "SELECT count(*) FROM tasks WHERE status = 'ready' AND assignee = 'queue'"
        ).fetchone()[0]
        kconn.close()
        return int(count)
    except Exception as exc:
        log(f"WARN queue depth check failed: {exc}")
        return 0


def get_pipeline_depth() -> int:
    if not os.path.exists(KANBAN_DB):
        return 0
    try:
        kconn = sqlite3.connect(f"file:{KANBAN_DB}?mode=ro", uri=True, timeout=10.0)
        count = kconn.execute(
            "SELECT count(*) FROM tasks WHERE status NOT IN ('done', 'archived', 'blocked', 'scheduled')"
        ).fetchone()[0]
        kconn.close()
        return int(count)
    except Exception as exc:
        log(f"WARN pipeline depth check failed: {exc}")
        return 0


def evaluate_and_trigger(conn: sqlite3.Connection, now: datetime, no_trigger: bool) -> None:
    global _LAST_BACKPRESSURE_LOG
    pending_total, breaking_count = conn.execute(
        "SELECT count(*), COALESCE(SUM(CASE WHEN tier='breaking' THEN 1 ELSE 0 END), 0) "
        "FROM candidate_inbox WHERE status = 'pending'"
    ).fetchone()
    if not pending_total:
        set_watcher_kv(conn, "backpressure_active", "0")
        return

    queue_depth = get_queue_depth()
    pipeline_depth = get_pipeline_depth()
    hard_cap = QUEUE_BACKPRESSURE + 2

    if pipeline_depth >= PIPELINE_BACKPRESSURE:
        set_watcher_kv(conn, "backpressure_active", "1")
        cur_state = (pipeline_depth, pending_total)
        now_m = time.monotonic()
        if _LAST_BACKPRESSURE_LOG[0] != cur_state or (now_m - _LAST_BACKPRESSURE_LOG[1]) >= 900.0:
            log(
                f"Backpressure active: pipeline_depth={pipeline_depth} >= {PIPELINE_BACKPRESSURE}, "
                f"holding {pending_total} pending items"
            )
            _LAST_BACKPRESSURE_LOG = (cur_state, now_m)
        return

    oldest_breaking_row = conn.execute(
        "SELECT MIN(discovered_at) FROM candidate_inbox WHERE status = 'pending' AND tier = 'breaking'"
    ).fetchone()
    last_run_dt = get_watcher_ts(conn, "last_collector_run_at")
    since_last_sec = (now - last_run_dt).total_seconds() if last_run_dt else 10**9

    breaking_cooldown = COLLECTOR_COOLDOWN_SEC * 2 if queue_depth >= hard_cap else COLLECTOR_COOLDOWN_SEC

    reason = None
    if breaking_count > 0 and oldest_breaking_row and oldest_breaking_row[0]:
        oldest_dt = datetime.strptime(oldest_breaking_row[0], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        age_sec = (now - oldest_dt).total_seconds()
        if age_sec >= BREAKING_DEBOUNCE_SEC and since_last_sec >= breaking_cooldown:
            reason = (
                f"breaking (count={breaking_count}, oldest_age={int(age_sec)}s, "
                f"queue_depth={queue_depth})"
            )

    if reason is None:
        if queue_depth >= QUEUE_BACKPRESSURE:
            set_watcher_kv(conn, "backpressure_active", "1")
            cur_state = (queue_depth, pending_total)
            now_m = time.monotonic()
            if _LAST_BACKPRESSURE_LOG[0] != cur_state or (now_m - _LAST_BACKPRESSURE_LOG[1]) >= 900.0:
                log(
                    f"Backpressure active: queue_depth={queue_depth} >= {QUEUE_BACKPRESSURE}, "
                    f"holding {pending_total} pending normal items"
                )
                _LAST_BACKPRESSURE_LOG = (cur_state, now_m)
            return
        set_watcher_kv(conn, "backpressure_active", "0")
        _LAST_BACKPRESSURE_LOG = (None, 0.0)
        if since_last_sec >= COLLECTOR_COOLDOWN_SEC and (
            pending_total >= NORMAL_BATCH_MIN or since_last_sec >= NORMAL_MAX_WAIT_SEC
        ):
            reason = (
                f"normal (pending={pending_total}, queue_depth={queue_depth}, "
                f"since_last={int(since_last_sec)}s)"
            )
    else:
        set_watcher_kv(conn, "backpressure_active", "0")

    if reason is None:
        return

    if no_trigger:
        log(f"[no-trigger] Would trigger collector: {reason}")
        return

    lock_path = os.path.join(os.path.dirname(EDITORIAL_DB), ".collector.lock")
    lock_fd = open(lock_path, "w", encoding="utf-8")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("Collector lock already held, skipping trigger")
        lock_fd.close()
        return

    dispatched_ids: list[int] = []
    try:
        rows = conn.execute(
            """
            SELECT id FROM candidate_inbox
            WHERE status = 'pending'
            ORDER BY
                CASE WHEN tier = 'breaking' THEN 0 ELSE 1 END,
                CASE WHEN category IN ('ai_us','ai_cn','ai_eu','robotics_us','robotics_eu','robotics_cn','space') THEN 0 ELSE 1 END,
                discovered_at DESC
            LIMIT ?
            """,
            (DISPATCH_LIMIT,),
        ).fetchall()
        dispatched_ids = [r[0] for r in rows]
        if not dispatched_ids:
            return

        placeholders = ",".join("?" for _ in dispatched_ids)
        conn.execute(
            f"UPDATE candidate_inbox SET status = 'dispatched', dispatched_at = datetime('now') "
            f"WHERE id IN ({placeholders})",
            dispatched_ids,
        )
        conn.commit()

        log(f"Triggering collector ({reason}), dispatched={len(dispatched_ids)}")
        prompt = (
            "Запущен фоновый event-driven сбор (editorial-watcher). "
            "Выполни протокол из SOUL.md в inbox-режиме: "
            "1) Запусти `python3 /opt/hermes/scripts/prepare_candidates.py --from-inbox --hours 72`; "
            "2) Выбери 6-10 лучших кандидатов из INBOX_CANDIDATES, дочитай через web_extract по 1 URL на вызов (без лишнего web_search); "
            "3) Проверь дубли через check_ticket.py и создай карточки (Score >= 7.0) через create_ticket.py; "
            "4) Верни краткую сводку без [Run]-тикетов."
        )
        proc = subprocess.run(
            [HERMES_BIN, "-p", "collector", "chat", "--oneshot", "-Q", "-q", prompt],
            timeout=COLLECTOR_TIMEOUT_SEC,
            check=False,
        )
        if proc.returncode == 0:
            conn.execute(
                f"UPDATE candidate_inbox SET status = 'consumed' WHERE id IN ({placeholders})",
                dispatched_ids,
            )
            conn.commit()
            set_watcher_ts(conn, "last_collector_run_at", datetime.now(timezone.utc))
            inc_watcher_counter(conn, "collector_triggers_ok_total")
            log(f"Collector completed OK; marked {len(dispatched_ids)} items consumed")
        else:
            conn.execute(
                f"UPDATE candidate_inbox SET status = 'pending', dispatched_at = NULL "
                f"WHERE id IN ({placeholders}) AND status = 'dispatched'",
                dispatched_ids,
            )
            conn.commit()
            inc_watcher_counter(conn, "collector_triggers_error_total")
            log(f"ERROR collector exited with code {proc.returncode}; reverted items to pending")
    except Exception as exc:
        if dispatched_ids:
            placeholders = ",".join("?" for _ in dispatched_ids)
            conn.execute(
                f"UPDATE candidate_inbox SET status = 'pending', dispatched_at = NULL "
                f"WHERE id IN ({placeholders}) AND status = 'dispatched'",
                dispatched_ids,
            )
            conn.commit()
        inc_watcher_counter(conn, "collector_triggers_error_total")
        log(f"ERROR triggering collector: {exc}")
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        lock_fd.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Hermes Editorial background news watcher")
    parser.add_argument("--once", action="store_true", help="Run one RSS + SearXNG poll cycle and exit")
    parser.add_argument("--no-trigger", action="store_true", help="Do not invoke hermes -p collector")
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    conn = connect_db()
    ensure_schema(conn)

    last_rss_at = 0.0
    last_searxng_at = 0.0

    log(
        f"Started (rss={RSS_INTERVAL_SEC}s, searxng={SEARXNG_INTERVAL_SEC}s/{SEARXNG_BATCH_SIZE}, "
        f"breaking_debounce={BREAKING_DEBOUNCE_SEC}s, backpressure={QUEUE_BACKPRESSURE})"
    )

    try:
        while not _STOP_REQUESTED:
            now_mono = time.monotonic()
            now_utc = datetime.now(timezone.utc)
            set_watcher_ts(conn, "last_heartbeat_at", now_utc)

            if args.once or (now_mono - last_rss_at >= RSS_INTERVAL_SEC):
                poll_rss_batch(conn, now_utc)
                last_rss_at = time.monotonic()

            if args.once or (now_mono - last_searxng_at >= SEARXNG_INTERVAL_SEC):
                poll_searxng_batch(conn, now_utc)
                last_searxng_at = time.monotonic()

            expired = expire_old_pending(conn)
            if expired:
                log(f"Expired {expired} stale pending items (> {MAX_AGE_HOURS}h)")

            evaluate_and_trigger(conn, datetime.now(timezone.utc), args.no_trigger)

            if args.once:
                break
            for _ in range(TICK_SEC):
                if _STOP_REQUESTED:
                    break
                time.sleep(1)
    finally:
        conn.close()

    log("Stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
