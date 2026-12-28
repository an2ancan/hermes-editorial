#!/usr/bin/env python3
import argparse
import re
import sqlite3
from urllib.parse import urlparse, urlunparse
from urllib.request import Request, urlopen

EDITORIAL_DB = "/opt/hermes/data/editorial.db"
KANBAN_DB = "/root/.hermes/kanban/boards/editorial/kanban.db"
ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})", re.IGNORECASE)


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


def check_tg_alive(post_url: str, fallback_channel: str, fallback_msg_id: int) -> bool:
    target = ""
    if post_url and "t.me/" in post_url:
        target = f"{post_url}?embed=1"
    elif fallback_msg_id:
        target = f"https://t.me/{fallback_channel}/{fallback_msg_id}?embed=1"
    if not target:
        return False
    try:
        req = Request(target, headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(req, timeout=8) as r:
            html = r.read().decode("utf-8", errors="ignore")
        return "tgme_widget_message_text" in html
    except Exception:
        return False


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", required=True)
    p.add_argument("--keywords", nargs="*", default=[])
    p.add_argument("--exclude-task", default="")
    args = p.parse_args()

    conn = sqlite3.connect(EDITORIAL_DB)
    cur = conn.cursor()

    # 1. Exact URL / arXiv check (RU & EN)
    nu = norm_url(args.url)
    exact_hits = []
    for item_id, val in cur.execute("SELECT item_id, source_value FROM item_sources"):
        if val and norm_url(val) == nu:
            row = cur.execute(
                """
                SELECT title,
                       telegram_published, telegram_message_id, telegram_post_url,
                       telegram_published_en, telegram_message_id_en, telegram_post_url_en
                FROM editorial_items WHERE id = ?
                """,
                (item_id,),
            ).fetchone()
            if row:
                exact_hits.append((item_id, *row))

    print("=== URL_CHECK ===")
    if exact_hits:
        for iid, title, pub_ru, mid_ru, url_ru, pub_en, mid_en, url_en in exact_hits:
            print(
                f"EXACT_MATCH: id={iid} | ru_published={pub_ru} ({url_ru or '-'}) | "
                f"en_published={pub_en} ({url_en or '-'}) | title={title}"
            )
    else:
        print("NO_EXACT_URL_MATCH")

    # 2. FTS keyword search + live Telegram post verification
    print("\n=== PUBLISHED_RELATED ===")
    seen_ids = set()
    found_any = False
    for kw in args.keywords:
        clean_kw = re.sub(r"[^a-zA-Zа-яА-Я0-9_]", " ", kw).strip()
        if not clean_kw:
            continue
        tokens = [t for t in clean_kw.split() if len(t) > 2]
        if not tokens:
            continue
        fts_q = " OR ".join(tokens)
        try:
            rows = cur.execute(
                """
                SELECT e.id, e.title,
                       e.telegram_published, e.telegram_message_id, e.telegram_post_url, substr(e.telegram_text, 1, 180),
                       e.telegram_published_en, e.telegram_message_id_en, e.telegram_post_url_en, substr(e.telegram_text_en, 1, 180)
                FROM editorial_fts f
                JOIN editorial_items e ON e.id = f.item_id
                WHERE editorial_fts MATCH ? AND (e.telegram_published = 1 OR e.telegram_published_en = 1)
                LIMIT 5
                """,
                (fts_q,),
            ).fetchall()
        except Exception:
            rows = []

        for iid, title, pub_ru, mid_ru, url_ru, txt_ru, pub_en, mid_en, url_en, txt_en in rows:
            if iid in seen_ids:
                continue
            seen_ids.add(iid)

            if pub_ru and mid_ru and not check_tg_alive(url_ru, "ai_and_robots", mid_ru):
                cur.execute("UPDATE editorial_items SET telegram_published = 0 WHERE id = ?", (iid,))
                conn.commit()
                pub_ru = 0

            if pub_en and mid_en and not check_tg_alive(url_en, "sa2r_eng", mid_en):
                cur.execute("UPDATE editorial_items SET telegram_published_en = 0 WHERE id = ?", (iid,))
                conn.commit()
                pub_en = 0

            if not pub_ru and not pub_en:
                continue

            found_any = True
            links = []
            if pub_ru:
                links.append(f"RU: {url_ru or f'https://t.me/ai_and_robots/{mid_ru}'}")
            if pub_en:
                links.append(f"EN: {url_en or f'https://t.me/sa2r_eng/{mid_en}'}")
            snippet = re.sub(r"\s+", " ", (txt_ru or txt_en or ""))
            print(f"- [{' | '.join(links)}] {title}\n  Snippet: {snippet}")

    if not found_any:
        print("NO_PUBLISHED_MATCHES")
    conn.close()

    # 3. Active Kanban tasks check
    print("\n=== KANBAN_ACTIVE ===")
    try:
        kconn = sqlite3.connect(f"file:{KANBAN_DB}?mode=ro", uri=True)
    except Exception as e:
        print(f"KANBAN_DB_UNAVAILABLE ({e}) — use built-in kanban_list tool to verify active tasks")
        return
    kcur = kconn.cursor()
    ktasks = kcur.execute(
        "SELECT id, status, assignee, title FROM tasks WHERE status != 'done' ORDER BY created_at DESC LIMIT 40"
    ).fetchall()
    kconn.close()

    matched_k = []
    kw_lower = [k.lower() for k in args.keywords if len(k) > 2]
    for tid, st, ass, title in ktasks:
        if tid == args.exclude_task:
            continue
        tl = (title or "").lower()
        if any(k in tl for k in kw_lower):
            matched_k.append(f"- {tid} [{st} | {ass}] {title}")

    if matched_k:
        print("\n".join(matched_k))
    else:
        print("NO_ACTIVE_KANBAN_OVERLAP")


if __name__ == "__main__":
    main()
