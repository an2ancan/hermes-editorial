#!/usr/bin/env python3
import argparse
import json
import sqlite3
from pathlib import Path

CANDIDATE_PATHS = [
    Path("/opt/hermes/data"),
    Path.home() / ".hermes" / "editorial_data",
    Path("/root/.hermes/editorial_data"),
]

DATA_DIR = next((p for p in CANDIDATE_PATHS if (p / "editorial.db").exists()), CANDIDATE_PATHS[0])
DB_PATH = DATA_DIR / "editorial.db"
SOURCES_MD = DATA_DIR / "sources.md"

def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def cmd_get_sources(args):
    conn = get_conn()
    cur = conn.cursor()
    tables = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    
    target_table = "editorial_sources" if "editorial_sources" in tables else ("sources" if "sources" in tables else None)
    
    if target_table:
        cols = [r[1] for r in cur.execute(f"PRAGMA table_info({target_table})").fetchall()]
        active_clause = "active = 1" if "active" in cols else ("enabled = 1" if "enabled" in cols else "1=1")
        if getattr(args, "sample", None):
            import random
            parts = [int(x.strip()) for x in args.sample.split(",")]
            n_prim = parts[0]
            n_rad = parts[1] if len(parts) > 1 else 0
            radar_cats = ("media_triggers", "digests", "social_x")
            all_rows = [dict(r) for r in cur.execute(f"SELECT * FROM {target_table} WHERE {active_clause}").fetchall()]
            if getattr(args, "non_rss", False):
                all_rows = [
                    r for r in all_rows
                    if not (
                        (r.get("type") or r.get("kind") or "").lower() in ("rss", "atom", "feed")
                        or any(k in (r.get("url") or "").lower() for k in ("rss", "atom", "feed", ".xml", "export.arxiv.org"))
                    )
                ]
            primaries = [r for r in all_rows if r.get("category") not in radar_cats]
            radars = [r for r in all_rows if r.get("category") in radar_cats]
            sampled = random.sample(primaries, min(n_prim, len(primaries))) + random.sample(radars, min(n_rad, len(radars)))
            print(json.dumps(sampled, ensure_ascii=False, indent=2))
            return
        if args.category:
            rows = cur.execute(f"SELECT * FROM {target_table} WHERE {active_clause} AND category = ?", (args.category,)).fetchall()
        else:
            rows = cur.execute(f"SELECT * FROM {target_table} WHERE {active_clause}").fetchall()
        print(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2))
    elif SOURCES_MD.exists():
        content = SOURCES_MD.read_text(encoding="utf-8")
        if args.category:
            lines = [line for line in content.splitlines() if args.category.lower() in line.lower()]
            print("\n".join(lines) if lines else content)
        else:
            print(content)
    else:
        print(json.dumps({"error": "No editorial_sources table or sources.md found"}, ensure_ascii=False))

def cmd_add_source(args):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS editorial_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            url TEXT NOT NULL UNIQUE,
            category TEXT
        )
    """)
    cur.execute(
        "INSERT OR IGNORE INTO editorial_sources (name, url, category) VALUES (?, ?, ?)",
        (args.name, args.url, args.category),
    )
    conn.commit()
    print(json.dumps({"status": "ok", "name": args.name, "url": args.url, "category": args.category}, ensure_ascii=False))

def cmd_check(args):
    val = args.url.strip()
    conn = get_conn()
    cur = conn.cursor()
    row = cur.execute(
        "SELECT item_id, source_type, source_value FROM item_sources WHERE source_value = ? OR source_value LIKE ?",
        (val, f"%{val}%"),
    ).fetchone()
    if row:
        print(json.dumps({"exists": True, "item_id": row["item_id"], "source": row["source_value"]}, ensure_ascii=False))
    else:
        print(json.dumps({"exists": False, "query": val}, ensure_ascii=False))

def cmd_search(args):
    import re
    conn = get_conn()
    cur = conn.cursor()
    q = args.query.strip()
    tokens = [t for t in re.findall(r"[\w\-]+", q, flags=re.UNICODE) if len(t) >= 3]
    fts_q = " OR ".join(f'"{t}"*' for t in tokens) if tokens else q
    rows = []
    try:
        rows = cur.execute(
            "SELECT i.* FROM editorial_fts f JOIN editorial_items i ON f.item_id = i.id WHERE editorial_fts MATCH ? ORDER BY i.processed_at DESC LIMIT ?",
            (fts_q, args.limit),
        ).fetchall()
    except Exception:
        rows = []
    if not rows:
        search_terms = tokens if tokens else [q]
        text_cols = ["title", "authors", "summary", "reasoning", "tags", "telegram_text"]
        per_term = []
        params = []
        for term in search_terms:
            like = f"%{term}%"
            col_expr = " OR ".join([f"COALESCE({c}, '') LIKE ?" for c in text_cols] + ["COALESCE(s.source_value, '') LIKE ?"])
            per_term.append(f"({col_expr})")
            params.extend([like] * (len(text_cols) + 1))
        where = " OR ".join(per_term)
        rows = cur.execute(
            f"""
            SELECT DISTINCT i.* FROM editorial_items i
            LEFT JOIN item_sources s ON s.item_id = i.id
            WHERE {where}
            ORDER BY i.processed_at DESC
            LIMIT ?
            """,
            (*params, args.limit),
        ).fetchall()
    print(json.dumps({"query": q, "matches": [dict(r) for r in rows]}, ensure_ascii=False, indent=2))

def cmd_update_source(args):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE editorial_sources SET url = ? WHERE name = ? OR url = ?",
        (args.new_url.strip(), args.target.strip(), args.target.strip()),
    )
    conn.commit()
    print(json.dumps({"updated": cur.rowcount, "target": args.target, "new_url": args.new_url}, ensure_ascii=False))

def cmd_fetch_rss_cli(args):
    cmd_fetch_rss(args.url, args.hours)

def cmd_next_ticket(args):
    import re
    import sqlite3

    db_path = Path(args.db) if args.db else DB_PATH if args.db else DB_PATH
    if not db_path.exists():
        print(f"ERROR: DB not found at {db_path}")
        return

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    workers = ("info-summarizer", "fact-checker", "post-writer", "final-redactor")

    if not args.ignore_busy:
        cur.execute(
            """
            SELECT id, status, assignee, title
            FROM tasks
            WHERE status IN ('in_progress', 'review')
              AND assignee IN ('info-summarizer', 'fact-checker', 'post-writer', 'final-redactor')
              AND title NOT LIKE '[Run]%'
            ORDER BY created_at ASC
            LIMIT 1
            """
        )
        busy = cur.fetchone()
        if busy:
            print(f"BUSY: {busy['id']} | STATUS: {busy['status']} | ASSIGNEE: {busy['assignee']} | TITLE: {busy['title']}")
            conn.close()
            return

    # 1. Приоритет: возвращённые на доработку в info-summarizer (самый старый)
    cur.execute(
        """
        SELECT id, status, assignee, title, created_at
        FROM tasks
        WHERE status IN ('ready', 'changes_requested')
          AND assignee = 'info-summarizer'
          AND title NOT LIKE '[Run]%'
        ORDER BY created_at ASC
        LIMIT 1
        """
    )
    ret = cur.fetchone()
    if ret:
        m = re.search(r"\[Score:\s*([0-9]+(?:\.[0-9]+)?)\]", ret["title"], re.IGNORECASE)
        score = float(m.group(1)) if m else 0.0
        print(f"NEXT_TASK: {ret['id']}")
        print(f"SCORE: {score:.2f}")
        print("REASON: returned_to_info_summarizer")
        print(f"TITLE: {ret['title']}")
        conn.close()
        return

    # 2. Новые тикеты в ready для info-summarizer / dummy / без исполнителя — строгая сортировка по Score DESC
    cur.execute(
        """
        SELECT id, title, created_at
        FROM tasks
        WHERE status = 'ready'
          AND (assignee IN ('info-summarizer', 'dummy') OR assignee IS NULL OR assignee = '')
          AND title NOT LIKE '[Run]%'
        """
    )
    rows = cur.fetchall()
    conn.close()

    if not rows:
        print("NO_TICKETS")
        return

    scored = []
    for r in rows:
        m = re.search(r"\[Score:\s*([0-9]+(?:\.[0-9]+)?)\]", r["title"], re.IGNORECASE)
        score = float(m.group(1)) if m else -1.0
        scored.append((score, -r["created_at"], r["id"], r["title"]))

    scored.sort(key=lambda x: (-x[0], -x[1]))
    top_score, _, top_id, top_title = scored[0]

    print(f"NEXT_TASK: {top_id}")
    print(f"SCORE: {top_score:.2f}")
    print("REASON: highest_score")
    print(f"TITLE: {top_title}")

def cmd_fetch_all_rss(args):
    import sqlite3
    import urllib.request
    import xml.etree.ElementTree as ET
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from datetime import datetime, timezone, timedelta
    from email.utils import parsedate_to_datetime
    import re

    db_path = Path(args.db) if args.db else DB_PATH if args.db else DB_PATH
    if not db_path.exists():
        print(f"ERROR: DB not found at {db_path}")
        return

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = {r["name"] for r in cur.fetchall()}

    target_table = "editorial_sources" if "editorial_sources" in tables else ("sources" if "sources" in tables else None)
    if not target_table:
        print("ERROR: table 'editorial_sources' or 'sources' not found")
        conn.close()
        return

    cur.execute(f"PRAGMA table_info({target_table})")
    cols = {r["name"] for r in cur.fetchall()}

    where_active = "WHERE active = 1" if "active" in cols else ("WHERE enabled = 1" if "enabled" in cols else "")
    cur.execute(f"SELECT * FROM {target_table} {where_active}")
    sources = [dict(r) for r in cur.fetchall()]

    def norm_url(u):
        u = (u or "").strip().lower()
        u = re.sub(r"^https?://(www\.)?", "", u)
        u = re.sub(r"[?&]utm_[^&]+", "", u)
        return u.rstrip("/?&")

    known_urls = set()
    if "editorial_items" in tables:
        cur.execute("SELECT id FROM editorial_items WHERE id IS NOT NULL")
        known_urls.update(norm_url(r["id"]) for r in cur.fetchall() if r["id"])
    if "item_sources" in tables:
        cur.execute("SELECT source_value FROM item_sources WHERE source_value IS NOT NULL")
        known_urls.update(norm_url(r["source_value"]) for r in cur.fetchall() if r["source_value"])
    conn.close()

    rss_sources = []
    for s in sources:
        raw_url = (s.get("url") or "").strip()
        stype = (s.get("type") or s.get("kind") or "").lower()
        name = (s.get("name") or raw_url).strip()
        cat = (s.get("category") or "general").strip()

        if raw_url.startswith("search:"):
            continue
        if raw_url.startswith("rss:"):
            raw_url = raw_url[4:].strip()

        is_rss = (
            stype in ("rss", "atom", "feed")
            or any(k in raw_url.lower() for k in ("rss", "atom", "feed", ".xml", "export.arxiv.org"))
        )
        if raw_url.startswith("http") and is_rss:
            rss_sources.append((name, cat, raw_url))

    if not rss_sources:
        print("NO_RSS_SOURCES_IN_DB")
        return

    cutoff = datetime.now(timezone.utc) - timedelta(hours=args.hours)

    def fetch_one(src):
        name, cat, url = src
        items_out = []
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; EditorialBot/1.0)"},
            )
            import gzip, zlib
            with urllib.request.urlopen(req, timeout=12) as resp:
                raw = resp.read()
                enc = (resp.headers.get("Content-Encoding") or "").lower()
            if enc == "gzip" or raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            elif enc == "deflate":
                raw = zlib.decompress(raw)
            xml_str = raw.decode("utf-8", errors="replace")
            xml_str = re.sub(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", "&amp;", xml_str)
            try:
                root = ET.fromstring(xml_str)
                entries = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
            except ET.ParseError:
                raw_items = re.findall(r"<(?:item|entry)\b[^>]*>(.*?)</(?:item|entry)>", xml_str, re.S | re.I)
                if not raw_items:
                    raise
                entries = []
                for chunk in raw_items:
                    t_m = re.search(r"<title[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</title>", chunk, re.S | re.I)
                    l_m = re.search(r"<link[^>]*>(?:<!\[CDATA\[)?(https?://[^<\s]+)(?:\]\]>)?\s*</link>", chunk, re.S | re.I) or re.search(r'<link[^>]+href=["\'](https?://[^"\']+)["\']', chunk, re.I)
                    p_m = re.search(r"<(?:pubDate|published|updated|dc:date)[^>]*>(.*?)</(?:pubDate|published|updated|dc:date)>", chunk, re.S | re.I)
                    d_m = re.search(r"<(?:description|summary)[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</(?:description|summary)>", chunk, re.S | re.I)
                    fake = ET.Element("item")
                    for tag, m in [("title", t_m), ("link", l_m), ("pubDate", p_m), ("description", d_m)]:
                        sub = ET.SubElement(fake, tag)
                        sub.text = m.group(1).strip() if m else ""
                    entries.append(fake)

            for el in entries:
                title = (
                    el.findtext("title")
                    or el.findtext("{http://www.w3.org/2005/Atom}title")
                    or ""
                ).strip()
                title = re.sub(r"\s+", " ", title)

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

                desc = (
                    el.findtext("description")
                    or el.findtext("summary")
                    or el.findtext("{http://www.w3.org/2005/Atom}summary")
                    or ""
                )
                desc = re.sub(r"<[^>]+>", " ", desc)
                desc = re.sub(r"\s+", " ", desc).strip()[:240]

                items_out.append(
                    f"[{name} | {cat}] [{pub or 'no-date'}] {title}\n  URL: {link}\n  Summary: {desc}"
                )
            return name, items_out, None
        except Exception as e:
            return name, [], str(e)

    all_items = []
    by_feed = {}
    errors = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(fetch_one, s) for s in rss_sources]
        for fut in as_completed(futures):
            name, items, err = fut.result()
            if err:
                errors.append(f"{name}: {err}")
            else:
                if items:
                    by_feed[name] = items

    while by_feed and len(all_items) < args.limit:
        for fname in list(by_feed.keys()):
            all_items.append(by_feed[fname].pop(0))
            if not by_feed[fname]:
                del by_feed[fname]
            if len(all_items) >= args.limit:
                break

    print(f"RSS_FEEDS_CHECKED: {len(rss_sources)} | FRESH_CANDIDATES: {len(all_items)} | ERRORS: {len(errors)}")
    if errors:
        print("FAILED_FEEDS: " + "; ".join(errors[:10]))
    print("---")
    if all_items:
        print("\n".join(all_items[:args.limit]))
    else:
        print(f"NO_FRESH_ITEMS (за последние {args.hours}ч пусто)")

def cmd_random_queries(args):
    import random
    from datetime import datetime

    year = datetime.now().year
    pools = {
        "ai_models_infra": [
            f'"open weights" OR "open-source model" benchmark release {year}',
            f'site:github.com "technical report" OR "model weights" LLM OR VLM {year}',
            f'"inference" OR "speculative decoding" OR "KV cache" throughput speedup {year}',
            f'"reinforcement learning" reasoning model benchmark {year}',
            f'"world model" OR "video generation" physics benchmark {year}',
        ],
        "robotics_embodied": [
            f'"vision-language-action" OR "VLA" robot manipulation github {year}',
            f'"humanoid robot" locomotion OR manipulation sim-to-real {year}',
            f'"tactile sensing" OR "dexterous manipulation" robot learning {year}',
            f'"autonomous drone" OR "SLAM" OR "motion planning" open source {year}',
        ],
        "space_astro": [
            f'"JWST" OR "James Webb" discovery exoplanet OR galaxy {year}',
            f'"Starship" OR "Rocket Lab" OR "ESA" launch orbital test {year}',
            f'"astrophysics" OR "black hole" OR "dark matter" observation paper {year}',
            f'"lunar lander" OR "Mars rover" OR "satellite" mission update {year}',
        ],
        "russian_science": [
            f'site:habr.com (LLM OR VLA OR робототехника OR астрофизика) {year}',
            f'site:nplus1.ru (искусственный интеллект OR робот OR космос OR телескоп) {year}',
        ],
    }

    count = getattr(args, "count", 5) or 5
    chosen = []
    cats = list(pools.keys())
    random.shuffle(cats)
    idx = 0
    while len(chosen) < count:
        cat = cats[idx % len(cats)]
        candidates = [q for q in pools[cat] if q not in [x[1] for x in chosen]]
        if candidates:
            chosen.append((cat, random.choice(candidates)))
        idx += 1
        if idx > count * 4:
            break

    for cat, q in chosen:
        print(f"[{cat}] {q}")


def main():
    parser = argparse.ArgumentParser(description="Editorial Memory Tool")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rq = sub.add_parser("random-queries", help="Generate randomized web discovery queries")
    p_rq.add_argument("--count", type=int, default=5, help="Number of random queries to output")
    p_rq.set_defaults(func=cmd_random_queries)

    p_get = sub.add_parser("get-sources")
    p_get.add_argument("--category", default=None)
    p_get.add_argument("--sample", default=None, help="Random sample counts as PRIMARY,RADARS e.g. 12,4")
    p_get.add_argument("--non-rss", action="store_true", help="Exclude RSS/Atom feeds")
    p_get.set_defaults(func=cmd_get_sources)

    p_add = sub.add_parser("add-source")
    p_add.add_argument("name")
    p_add.add_argument("url")
    p_add.add_argument("--category", default="general")
    p_add.set_defaults(func=cmd_add_source)

    p_chk = sub.add_parser("check")
    p_chk.add_argument("url")
    p_chk.set_defaults(func=cmd_check)

    p_src = sub.add_parser("search")
    p_src.add_argument("query")
    p_src.add_argument("--limit", type=int, default=5)
    p_src.set_defaults(func=cmd_search)

    p_upd = sub.add_parser("update-source")
    p_upd.add_argument("target")
    p_upd.add_argument("new_url")
    p_upd.set_defaults(func=cmd_update_source)

    p_rss = sub.add_parser("fetch-rss")
    p_rss.add_argument("url")
    p_rss.add_argument("--hours", type=int, default=72)
    p_rss.set_defaults(func=cmd_fetch_rss_cli)

    p_next = sub.add_parser("next-ticket")
    p_next.add_argument("--db", default="/root/.hermes/kanban/boards/editorial/kanban.db")
    p_next.add_argument("--ignore-busy", action="store_true")
    p_next.set_defaults(func=cmd_next_ticket)

    p_all_rss = sub.add_parser("fetch-all-rss")
    p_all_rss.add_argument("--db", default=None)
    p_all_rss.add_argument("--hours", type=int, default=72)
    p_all_rss.add_argument("--limit", type=int, default=100)
    p_all_rss.set_defaults(func=cmd_fetch_all_rss)

    args = parser.parse_args()
    args.func(args)


def cmd_fetch_rss(url: str, hours: int = 72):
    import urllib.request
    import xml.etree.ElementTree as ET
    from datetime import datetime, timezone, timedelta
    from email.utils import parsedate_to_datetime
    import re

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; AIAndRobotsBot/1.0)"})
    raw = urllib.request.urlopen(req, timeout=12).read()
    root = ET.fromstring(raw)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)

    entries = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
    out = []
    for el in entries[:30]:
        title = (el.findtext("title") or el.findtext("{http://www.w3.org/2005/Atom}title") or "").strip()
        link = (el.findtext("link") or "").strip()
        if not link:
            l_el = el.find("{http://www.w3.org/2005/Atom}link")
            if l_el is not None:
                link = l_el.attrib.get("href", "")
        pub = (
            el.findtext("pubDate")
            or el.findtext("published")
            or el.findtext("updated")
            or el.findtext("{http://www.w3.org/2005/Atom}published")
            or el.findtext("{http://www.w3.org/2005/Atom}updated")
            or el.findtext("{http://purl.org/dc/elements/1.1/}date")
            or ""
        ).strip()
        desc = (
            el.findtext("description")
            or el.findtext("summary")
            or el.findtext("{http://www.w3.org/2005/Atom}summary")
            or ""
        )
        desc = re.sub(r"<[^>]+>", " ", desc)
        desc = re.sub(r"\s+", " ", desc).strip()[:280]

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
        out.append(f"- [{pub or 'no-date'}] {title}\n  URL: {link}\n  Summary: {desc}")

    print("\n".join(out) if out else f"NO_FRESH_ITEMS (за последние {hours}ч пусто)")

if __name__ == "__main__":
    main()
