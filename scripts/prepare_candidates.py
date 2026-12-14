#!/usr/bin/env python3
import argparse
import os
import re
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse, urlunparse
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

EDITORIAL_DB = os.environ.get("EDITORIAL_DB_PATH", "/opt/hermes/data/editorial.db")
KANBAN_DB = os.environ.get("KANBAN_DB_PATH", "/root/.hermes/kanban/boards/editorial/kanban.db")

STOP_PATTERNS = re.compile(
    r"\b(webinar|hiring|careers|job opening|podcast|newsletter|weekly roundup|"
    r"digest|sponsored|partner content|press release|join us at|register now|"
    r"ваканси|вебинар|подкаст|дайджест|мероприяти|конференци)\b",
    re.IGNORECASE,
)

ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})", re.IGNORECASE)
URL_RE = re.compile(r"https?://[^\s<>\"')]+")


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


def load_known_state():
    known_urls = set()
    known_titles = []

    try:
        conn = sqlite3.connect(EDITORIAL_DB)
        cur = conn.cursor()
        for (val,) in cur.execute("SELECT source_value FROM item_sources"):
            if val:
                known_urls.add(norm_url(val))
        for (title,) in cur.execute(
            "SELECT title FROM editorial_items WHERE processed_at >= datetime('now', '-30 days')"
        ):
            if title:
                nt = norm_title(title)
                if len(nt) > 12:
                    known_titles.append(nt)
        conn.close()
    except Exception as e:
        print(f"WARN editorial.db: {e}", file=sys.stderr)

    try:
        kconn = sqlite3.connect(f"file:{KANBAN_DB}?mode=ro", uri=True)
        kcur = kconn.cursor()
        for title, body in kcur.execute("SELECT title, body FROM tasks"):
            if title:
                nt = norm_title(title)
                if len(nt) > 12:
                    known_titles.append(nt)
            if body:
                for u in URL_RE.findall(body):
                    known_urls.add(norm_url(u))
        kconn.close()
    except Exception as e:
        print(f"WARN kanban.db: {e}", file=sys.stderr)

    return known_urls, known_titles


def take_round_robin(items: list, count: int, cursor_key: str) -> tuple[list, int, int]:
    """Детерминированно забирает count элементов по кругу и сохраняет курсор в editorial.db."""
    total = len(items)
    if total == 0 or count <= 0:
        return [], 0, 0
    count = min(count, total)

    conn = sqlite3.connect(EDITORIAL_DB)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS collector_rr_state (
            cursor_key TEXT PRIMARY KEY,
            offset INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT DEFAULT (datetime('now'))
        )
        """
    )
    row = cur.execute(
        "SELECT offset FROM collector_rr_state WHERE cursor_key = ?", (cursor_key,)
    ).fetchone()
    start = (row[0] % total) if row else 0
    picked = [items[(start + i) % total] for i in range(count)]
    next_offset = (start + count) % total

    cur.execute(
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
    conn.close()
    return picked, start, next_offset


FOLLOWUP_RE = re.compile(
    r"\b(open[- ]weights|open[- ]source|github|code released|weights released|"
    r"launch|landing|flight \d+|v\d+|part 2|update|benchmark|открыл[аи]? веса|код)\b",
    re.IGNORECASE,
)


def is_similar_title(nt: str, known_titles: list[str], threshold: float = 0.85) -> bool:
    if len(nt) < 15 or FOLLOWUP_RE.search(nt):
        return False
    for kt in known_titles:
        if abs(len(nt) - len(kt)) > max(len(nt), len(kt)) * 0.35:
            continue
        if SequenceMatcher(None, nt, kt).ratio() >= threshold:
            return True
    return False


def fetch_feed(src, cutoff, known_urls):
    sid, name, url, cat = src
    try:
        req = Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; HermesEditorial/1.0)"})
        with urlopen(req, timeout=10) as resp:
            raw = resp.read(4_194_304)
        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            root = ET.fromstring(re.sub(rb'"(xmlns[:=])', rb'" \1', raw))
        entries = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
        out = []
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

            if not link or norm_url(link) in known_urls:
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

            dt = None
            if pub:
                try:
                    dt = parsedate_to_datetime(pub)
                except Exception:
                    try:
                        dt = datetime.fromisoformat(pub.replace("Z", "+00:00"))
                    except Exception:
                        pass
            if dt is not None:
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt < cutoff:
                    continue
                pub_short = dt.strftime("%Y-%m-%d %H:%M")
            else:
                pub_short = "no-date"

            desc = (
                el.findtext("description")
                or el.findtext("summary")
                or el.findtext("{http://www.w3.org/2005/Atom}summary")
                or ""
            )
            desc = re.sub(r"<[^>]+>", " ", desc)
            desc = re.sub(r"\s+", " ", desc).strip()[:180]
            if STOP_PATTERNS.search(desc):
                continue

            out.append({
                "source": name,
                "cat": cat,
                "pub": pub_short,
                "title": title,
                "norm_title": norm_title(title),
                "url": link,
                "norm_url": norm_url(link),
                "desc": desc,
            })
        return name, out, None
    except Exception as e:
        return name, [], str(e)


def build_discovery_queries() -> list[str]:
    year = datetime.now().year
    return [
        f'"open weights" OR "technical report" LLM OR VLM benchmark {year}',
        f'"vision-language-action" OR "humanoid robot" sim-to-real github {year}',
        f'"JWST" OR "astrophysics" OR "orbital launch" discovery {year}',
        f'"reinforcement learning" OR "combinatorial optimization" solver benchmark {year}',
        f'site:habr.com (LLM OR VLA OR робототехника OR астрофизика) {year}',
        f'site:nplus1.ru (искусственный интеллект OR робот OR космос) {year}',
    ]


def run_from_inbox(args, known_urls: set, known_titles: list[str]) -> None:
    conn = sqlite3.connect(EDITORIAL_DB, timeout=30.0)
    conn.execute(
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
        )
        """
    )
    rows = conn.execute(
        """
        SELECT url, norm_url, title, norm_title, source_name, category, summary, published_at, tier
        FROM candidate_inbox
        WHERE status IN ('dispatched', 'pending')
          AND discovered_at >= datetime('now', ?)
        ORDER BY
            CASE WHEN status = 'dispatched' THEN 0 ELSE 1 END,
            CASE WHEN tier = 'breaking' THEN 0 ELSE 1 END,
            discovered_at DESC
        LIMIT ?
        """,
        (f"-{args.hours} hours", args.inbox_limit * 2),
    ).fetchall()
    conn.close()

    selected = []
    seen_batch_urls = set()
    seen_batch_titles = list(known_titles)
    for url, nu, title, nt, source_name, category, summary, pub, tier in rows:
        if nu in known_urls or nu in seen_batch_urls:
            continue
        if STOP_PATTERNS.search(title) or STOP_PATTERNS.search(summary or ""):
            continue
        if is_similar_title(nt, seen_batch_titles):
            continue
        seen_batch_urls.add(nu)
        seen_batch_titles.append(nt)
        selected.append({
            "tier": tier or "normal",
            "cat": category,
            "source": source_name,
            "pub": pub or "no-date",
            "title": title,
            "url": url,
            "desc": (summary or "")[:180],
        })
        if len(selected) >= args.inbox_limit:
            break

    print(
        f"STATS: mode=inbox raw_inbox={len(rows)} deduped_inbox={len(selected)} queries={args.queries}"
    )
    print("=== INBOX_CANDIDATES ===")
    for i, it in enumerate(selected, 1):
        print(
            f"{i}. [{it['tier'].upper()} | {it['cat']} | {it['source']} | {it['pub']}] {it['title']}\n"
            f"   URL: {it['url']}\n   {it['desc']}"
        )

    if args.queries > 0:
        query_pool = build_discovery_queries()
        sampled_queries, _, _ = take_round_robin(query_pool, args.queries, "discovery_queries")
        print("\n=== DISCOVERY_QUERIES (use web_search last 3 days) ===")
        for q in sampled_queries:
            print(f"- {q}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--hours", type=int, default=72)
    p.add_argument("--rss-limit", type=int, default=90)
    p.add_argument("--non-rss-sample", type=int, default=8)
    p.add_argument("--queries", type=int, default=None)
    p.add_argument("--from-inbox", action="store_true")
    p.add_argument("--inbox-limit", type=int, default=40)
    args = p.parse_args()

    if args.queries is None:
        args.queries = 0 if args.from_inbox else 4

    known_urls, known_titles = load_known_state()
    if args.from_inbox:
        run_from_inbox(args, known_urls, known_titles)
        return

    cutoff = datetime.now(timezone.utc) - timedelta(hours=args.hours)

    conn = sqlite3.connect(EDITORIAL_DB)
    cur = conn.cursor()
    all_sources = cur.execute(
        "SELECT id, name, url, category FROM editorial_sources WHERE is_active = 1 ORDER BY id ASC"
    ).fetchall()
    conn.close()

    rss_sources = [
        s for s in all_sources
        if not s[2].startswith("search:")
        and any(k in s[2].lower() for k in ("rss", "feed", "atom", ".xml", "export.arxiv.org"))
    ]
    non_rss_sources = [s for s in all_sources if s not in rss_sources]

    by_feed = {}
    errors = 0
    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = [pool.submit(fetch_feed, s, cutoff, known_urls) for s in rss_sources]
        for fut in as_completed(futs):
            name, items, err = fut.result()
            if err:
                errors += 1
            elif items:
                by_feed[name] = items

    selected = []
    seen_batch_urls = set()
    seen_batch_titles = list(known_titles)

    while by_feed and len(selected) < args.rss_limit:
        for fname in list(by_feed.keys()):
            item = by_feed[fname].pop(0)
            if not by_feed[fname]:
                del by_feed[fname]
            if item["norm_url"] in seen_batch_urls:
                continue
            if is_similar_title(item["norm_title"], seen_batch_titles):
                continue
            seen_batch_urls.add(item["norm_url"])
            seen_batch_titles.append(item["norm_title"])
            selected.append(item)
            if len(selected) >= args.rss_limit:
                break

    sampled_non_rss, nr_start, nr_next = take_round_robin(
        non_rss_sources, args.non_rss_sample, "non_rss_sources"
    )

    query_pool = build_discovery_queries()
    sampled_queries, q_start, q_next = take_round_robin(
        query_pool, args.queries, "discovery_queries"
    )

    print(
        f"STATS: rss_feeds={len(rss_sources)} errors={errors} "
        f"deduped_rss={len(selected)} non_rss={len(sampled_non_rss)} (rr {nr_start}->{nr_next}/{len(non_rss_sources)}) "
        f"queries={len(sampled_queries)} (rr {q_start}->{q_next}/{len(query_pool)})"
    )
    print("=== RSS_CANDIDATES ===")
    for i, it in enumerate(selected, 1):
        print(f"{i}. [{it['cat']} | {it['source']} | {it['pub']}] {it['title']}\n   URL: {it['url']}\n   {it['desc']}")

    print("\n=== NON_RSS_SOURCES (use web_search last 3 days) ===")
    for _, name, url, cat in sampled_non_rss:
        print(f"- [{cat}] {name}: {url}")

    print("\n=== DISCOVERY_QUERIES (use web_search last 3 days) ===")
    for q in sampled_queries:
        print(f"- {q}")


if __name__ == "__main__":
    main()
