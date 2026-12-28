#!/usr/bin/env python3
from difflib import SequenceMatcher
import html
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from urllib.parse import urlparse, urlunparse

KANBAN_DB = Path(
    os.environ.get("KANBAN_DB_PATH", "/root/.hermes/kanban/boards/editorial/kanban.db")
)
EDITORIAL_DB = Path(os.environ.get("EDITORIAL_DB_PATH", "/opt/hermes/data/editorial.db"))
HERMES_BIN = os.environ.get("HERMES_BIN", "/root/.local/bin/hermes")
POSTS_DIR = Path("/opt/hermes/data/posts")
IMAGES_DIR = Path("/opt/hermes/data/images")
PUBLISH_SCRIPT = Path("/opt/hermes/scripts/publish_telegram.py")
REDDIT_DRAFT_SCRIPT = Path("/opt/hermes/scripts/reddit_draft.py")
REDDIT_MIN_SCORE = 0.0  # 0.0 = слать драфт на все EN-посты; поставьте 8.0 или 8.5 для отбора лучших

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})", re.IGNORECASE)
TG_LINK_RE = re.compile(
    r'<a\s+href=["\']https?://t\.me/(ai_and_robots|sa2r_eng)/(\d+)["\'][^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)

STOPWORDS = {
    "about", "after", "also", "been", "before", "being", "between", "both",
    "could", "during", "first", "from", "have", "here", "into", "just",
    "more", "most", "much", "over", "said", "same", "some", "such", "than",
    "that", "their", "them", "then", "there", "these", "they", "this",
    "through", "under", "very", "were", "what", "when", "where", "which",
    "while", "with", "would", "your", "более", "будет", "были", "было",
    "быть", "всех", "всего", "даже", "если", "есть", "затем", "здесь",
    "или", "источник", "когда", "которая", "которые", "который", "лишь",
    "между", "может", "можно", "назад", "наши", "него", "нее", "них",
    "однако", "очень", "после", "почти", "причем", "против", "свои", "себя",
    "сейчас", "также", "такие", "такой", "теперь", "только", "чтобы", "этих",
    "этого", "этом", "этот",
}


def extract_score(title: str) -> float:
    m = re.search(r"\[Score:\s*([0-9]+(?:\.[0-9]+)?)\]", title or "", re.IGNORECASE)
    return float(m.group(1)) if m else 0.0


def _clean_title(title: str) -> str:
    return re.sub(r"^\[Score:\s*[\d.]+\]\s*", "", title or "", flags=re.IGNORECASE).strip()


def _strip_html(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", html.unescape(txt)).strip()


def _norm_title(t: str) -> str:
    t = _clean_title(t).lower()
    t = re.sub(r"[^a-zA-Zа-яА-Я0-9\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _sig_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-zA-Zа-яА-Я0-9]{4,}", (text or "").lower())
    return {w for w in words if w not in STOPWORDS and not w.isdigit()}


def _norm_url(u: str) -> str:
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


def _image_for_id(tid: str, suffix: str = ""):
    for ext in IMAGE_EXTS:
        cand = IMAGES_DIR / f"{tid}{suffix}{ext}"
        if cand.is_file():
            return cand
    return None


def _referenced_task_ids(text: str, exclude: str):
    seen = []
    for ref in re.findall(r"\bt_[0-9a-f]{6,}\b", text or ""):
        if ref != exclude and ref not in seen:
            seen.append(ref)
    return seen


def _meta_from_result(result_raw):
    if not result_raw:
        return {}
    try:
        data = json.loads(result_raw) if isinstance(result_raw, str) else result_raw
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else data
    return meta if isinstance(meta, dict) else {}


def _resolve_post_file(task_id: str, body: str, meta: dict, suffix: str = ""):
    meta_key = "post_html_en" if suffix == "_en" else "post_html"
    own = POSTS_DIR / f"{task_id}{suffix}.html"
    if own.is_file():
        return own
    if meta.get(meta_key):
        POSTS_DIR.mkdir(parents=True, exist_ok=True)
        own.write_text(meta[meta_key], encoding="utf-8")
        return own
    for ref in _referenced_task_ids(body, task_id):
        cand = POSTS_DIR / f"{ref}{suffix}.html"
        if cand.is_file():
            return cand
    return own


def _resolve_image(task_id: str, body: str, meta: dict):
    ip = meta.get("image_path")
    if ip and Path(ip).is_file():
        return Path(ip)
    img = _image_for_id(task_id)
    if img:
        return img
    for ref in _referenced_task_ids(body, task_id):
        cand = _image_for_id(ref)
        if cand:
            return cand
    return None


def _resolve_en_image(task_id: str, body: str, fallback_image):
    img = _image_for_id(task_id, suffix="_en")
    if img:
        return img
    for ref in _referenced_task_ids(body, task_id):
        cand = _image_for_id(ref, suffix="_en")
        if cand:
            return cand
    return fallback_image


def _get_pub_status(task_id: str, body: str):
    if not EDITORIAL_DB.exists():
        return False, False
    url_match = re.search(r"\*\*URL:\*\*\s*(https?://\S+)", body or "")
    if not url_match:
        url_match = re.search(r"https?://\S+", body or "")
    source_url = (
        url_match.group(1)
        if (url_match and url_match.lastindex)
        else (url_match.group(0) if url_match else "")
    ).rstrip(".,)")
    item_id = source_url if source_url else task_id
    try:
        with sqlite3.connect(f"file:{EDITORIAL_DB}?mode=ro", uri=True, timeout=10.0) as conn:
            row = conn.execute(
                "SELECT telegram_published, telegram_published_en FROM editorial_items WHERE id = ?",
                (item_id,),
            ).fetchone()
            if row:
                return bool(row[0]), bool(row[1])
            if source_url:
                nu = _norm_url(source_url)
                for val, pub_ru, pub_en in conn.execute(
                    """
                    SELECT s.source_value, e.telegram_published, e.telegram_published_en
                    FROM item_sources s
                    JOIN editorial_items e ON e.id = s.item_id
                    """
                ):
                    if val and _norm_url(val) == nu:
                        return bool(pub_ru), bool(pub_en)
    except Exception:
        pass
    return False, False


def _find_suspicious_duplicates(
    title: str,
    post_text: str,
    editorial_db: Path = EDITORIAL_DB,
    days: int = 14,
) -> list[dict]:
    """Find recently published editorial_items that look semantically close to candidate."""
    if not editorial_db.exists():
        return []

    cand_nt = _norm_title(title)
    cand_tokens = _sig_tokens(f"{_clean_title(title)} {post_text[:300]}")
    if not cand_nt and not cand_tokens:
        return []

    scored: dict[str, tuple[float, dict]] = {}
    try:
        with sqlite3.connect(f"file:{editorial_db}?mode=ro", uri=True, timeout=10.0) as conn:
            rows = conn.execute(
                """
                SELECT id, title, summary, processed_at
                FROM editorial_items
                WHERE (telegram_published = 1 OR telegram_published_en = 1)
                  AND processed_at >= datetime('now', ?)
                ORDER BY processed_at DESC
                LIMIT 200
                """,
                (f"-{days} days",),
            ).fetchall()

            for item_id, pub_title, pub_summary, pub_at in rows:
                pub_nt = _norm_title(pub_title or "")
                title_ratio = (
                    SequenceMatcher(None, cand_nt, pub_nt).ratio()
                    if cand_nt and pub_nt
                    else 0.0
                )
                pub_tokens = _sig_tokens(f"{_clean_title(pub_title or '')} {pub_summary or ''}")
                shared = cand_tokens & pub_tokens
                union = cand_tokens | pub_tokens
                jaccard = (len(shared) / len(union)) if union else 0.0

                is_match = (
                    title_ratio >= 0.45
                    or len(shared) >= 3
                    or (len(shared) >= 2 and jaccard >= 0.25)
                )
                if is_match:
                    score = max(title_ratio, jaccard + 0.15 * len(shared))
                    scored[item_id] = (
                        score,
                        {
                            "id": item_id,
                            "title": pub_title or "",
                            "summary": _strip_html(pub_summary or "")[:240],
                            "processed_at": pub_at or "",
                            "match_reason": f"title_sim={title_ratio:.2f}, shared={sorted(shared)[:5]}",
                        },
                    )

            has_fts = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='editorial_fts'"
            ).fetchone()
            if has_fts and cand_tokens:
                top_q = sorted(cand_tokens, key=len, reverse=True)[:4]
                fts_expr = " OR ".join(t for t in top_q if t.isalnum())
                if fts_expr:
                    fts_rows = conn.execute(
                        """
                        SELECT e.id, e.title, e.summary, e.processed_at
                        FROM editorial_fts f
                        JOIN editorial_items e ON e.id = f.item_id
                        WHERE editorial_fts MATCH ?
                          AND (e.telegram_published = 1 OR e.telegram_published_en = 1)
                          AND e.processed_at >= datetime('now', ?)
                        LIMIT 5
                        """,
                        (fts_expr, f"-{days} days"),
                    ).fetchall()
                    for item_id, pub_title, pub_summary, pub_at in fts_rows:
                        if item_id in scored:
                            continue
                        pub_tokens = _sig_tokens(f"{_clean_title(pub_title or '')} {pub_summary or ''}")
                        shared = cand_tokens & pub_tokens
                        if len(shared) >= 2:
                            scored[item_id] = (
                                0.35 + 0.1 * len(shared),
                                {
                                    "id": item_id,
                                    "title": pub_title or "",
                                    "summary": _strip_html(pub_summary or "")[:240],
                                    "processed_at": pub_at or "",
                                    "match_reason": f"fts_shared={sorted(shared)[:5]}",
                                },
                            )
    except Exception as exc:
        print(f"WARN duplicate pre-screen failed: {exc}")
        return []

    ranked = sorted(scored.values(), key=lambda x: -x[0])
    return [item for _, item in ranked[:3]]


def _llm_judge_duplicate(
    candidate_title: str,
    candidate_text: str,
    matches: list[dict],
) -> tuple[str, str]:
    """Ask publisher LLM (claude-haiku-5-5) whether candidate duplicates any suspicious match."""
    matches_block = "\n".join(
        f"{i}. [{m['processed_at']}] {m['title']}\n   Summary: {m['summary']}"
        for i, m in enumerate(matches, 1)
    )
    prompt = (
        "Ты строгий редактор. Не вызывай никакие инструменты и не открывай файлы.\n"
        "Определи, является ли кандидат ДУБЛИКАТОМ уже вышедшего поста.\n"
        "Правила:\n"
        "- DUPLICATE: то же самое событие/статья/релиз с перефразированием или другими деталями без нового инфоповода.\n"
        "- FOLLOWUP: заметное развитие темы (открыли веса/код после анонса, вышел следующий этап миссии, независимые бенчмарки).\n"
        "- DISTINCT: другая статья, модель, миссия или исследование.\n\n"
        f"КАНДИДАТ:\nЗаголовок: {_clean_title(candidate_title)}\n"
        f"Текст: {candidate_text[:600]}\n\n"
        f"УЖЕ ОПУБЛИКОВАННЫЕ ПОХОЖИЕ ПОСТЫ:\n{matches_block}\n\n"
        'Ответь СТРОГО одним JSON-объектом: {"verdict": "DUPLICATE|FOLLOWUP|DISTINCT", "reason": "<кратко по-русски>"}'
    )
    try:
        proc = subprocess.run(
            [HERMES_BIN, "-p", "publisher", "chat", "--oneshot", "-Q", "-q", prompt],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        raw_out = (proc.stdout or "").strip()
        if proc.returncode != 0:
            return "ERROR", f"exit={proc.returncode}: {(proc.stderr or raw_out)[:200]}"
        m = re.search(r"\{[^{}]*\}", raw_out, re.S)
        if not m:
            return "ERROR", f"no JSON in response: {raw_out[:200]}"
        data = json.loads(m.group(0))
        verdict = str(data.get("verdict", "")).strip().upper()
        reason = str(data.get("reason", "")).strip()
        if verdict not in ("DUPLICATE", "FOLLOWUP", "DISTINCT"):
            return "ERROR", f"invalid verdict: {verdict!r}"
        return verdict, reason
    except Exception as exc:
        return "ERROR", str(exc)


def _load_valid_tg_ids(editorial_db: Path, lang: str) -> set[int]:
    if not editorial_db.exists():
        return set()
    col = "telegram_message_id_en" if lang == "en" else "telegram_message_id"
    try:
        with sqlite3.connect(f"file:{editorial_db}?mode=ro", uri=True, timeout=10.0) as conn:
            rows = conn.execute(
                f"SELECT {col} FROM editorial_items WHERE {col} IS NOT NULL"
            ).fetchall()
            return {int(r[0]) for r in rows if r[0]}
    except Exception:
        return set()


def _load_tg_counterparts(editorial_db: Path) -> tuple[dict[int, int], dict[int, int]]:
    """Return ({ru_id: en_id}, {en_id: ru_id}) maps for published bilingual pairs."""
    if not editorial_db.is_file():
        return {}, {}
    try:
        with sqlite3.connect(str(editorial_db)) as conn:
            rows = conn.execute(
                "SELECT telegram_message_id, telegram_message_id_en FROM editorial_items "
                "WHERE telegram_published = 1 AND telegram_published_en = 1 "
                "AND telegram_message_id IS NOT NULL AND telegram_message_id_en IS NOT NULL"
            ).fetchall()
        ru_to_en: dict[int, int] = {}
        en_to_ru: dict[int, int] = {}
        for ru_id, en_id in rows:
            if ru_id and en_id:
                ru_to_en[int(ru_id)] = int(en_id)
                en_to_ru[int(en_id)] = int(ru_id)
        return ru_to_en, en_to_ru
    except Exception:
        return {}, {}


def _sanitize_internal_links(
    post_file: Path, lang: str, editorial_db: Path = EDITORIAL_DB
) -> int:
    """Rewrite cross-language links to their matching counterpart or strip unverified t.me links."""
    if not post_file.is_file():
        return 0
    raw = post_file.read_text(encoding="utf-8")
    expected_channel = "sa2r_eng" if lang == "en" else "ai_and_robots"
    valid_ids = _load_valid_tg_ids(editorial_db, lang)
    ru_to_en, en_to_ru = _load_tg_counterparts(editorial_db)
    cross_map = ru_to_en if lang == "en" else en_to_ru
    stripped = 0
    rewritten = 0

    def _replace(match: re.Match) -> str:
        nonlocal stripped, rewritten
        channel = match.group(1).lower()
        msg_id = int(match.group(2))
        anchor = match.group(3)
        if channel == expected_channel and msg_id in valid_ids:
            return match.group(0)
        if channel != expected_channel:
            target_id = cross_map.get(msg_id)
            if target_id and target_id in valid_ids:
                rewritten += 1
                return f'<a href="https://t.me/{expected_channel}/{target_id}">{anchor}</a>'
        stripped += 1
        return anchor

    cleaned = TG_LINK_RE.sub(_replace, raw)
    if (stripped > 0 or rewritten > 0) and cleaned != raw:
        post_file.write_text(cleaned, encoding="utf-8")
        print(
            f"SANITIZED_LINKS ({post_file.name}, lang={lang}): "
            f"rewritten={rewritten}, stripped={stripped}"
        )
    return stripped + rewritten


def _run_publish(task_id: str, post_file: Path, image_file, lang: str) -> bool:
    cmd = ["python3", str(PUBLISH_SCRIPT), task_id, str(post_file), "--lang", lang]
    if image_file and image_file.is_file():
        cmd.insert(4, str(image_file))
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.stdout.strip():
        print(proc.stdout.strip())
    if proc.stderr.strip():
        print(proc.stderr.strip())
    return proc.returncode == 0 and "SUCCESS" in proc.stdout


def _send_reddit_draft(post_en: Path, score: float):
    if not REDDIT_DRAFT_SCRIPT.is_file() or not post_en.is_file():
        return
    try:
        proc = subprocess.run(
            [
                "python3",
                str(REDDIT_DRAFT_SCRIPT),
                "--html-file",
                str(post_en),
                "--score",
                f"{score:.2f}",
                "--min-score",
                f"{REDDIT_MIN_SCORE:.2f}",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.stdout.strip():
            print(f"REDDIT_DRAFT: {proc.stdout.strip()}")
        if proc.returncode != 0 and proc.stderr.strip():
            print(f"WARNING: reddit_draft failed: {proc.stderr.strip()}")
    except Exception as e:
        print(f"WARNING: reddit_draft exception: {e}")


def main():
    if not KANBAN_DB.exists():
        print("NO_KANBAN_DB")
        return

    target_id = sys.argv[1].strip() if len(sys.argv) > 1 else None

    with sqlite3.connect(str(KANBAN_DB)) as conn:
        conn.row_factory = sqlite3.Row
        if target_id:
            rows = conn.execute(
                "SELECT id, title, body, created_at, result FROM tasks "
                "WHERE id = ? AND status = 'ready' AND assignee = 'queue'",
                (target_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, title, body, created_at, result FROM tasks "
                "WHERE status = 'ready' AND assignee = 'queue' AND title NOT LIKE '[Run]%'"
            ).fetchall()

    if not rows:
        print(f"NO_APPROVED_POSTS (target_id={target_id})" if target_id else "NO_APPROVED_POSTS")
        return

    ordered = sorted(rows, key=lambda r: (-extract_score(r["title"]), r["created_at"] or 0))
    for cand in ordered:
        task_id = cand["id"]
        score = extract_score(cand["title"])
        body = cand["body"] or ""
        meta = _meta_from_result(cand["result"])

        post_ru = _resolve_post_file(task_id, body, meta, suffix="")
        post_en = _resolve_post_file(task_id, body, meta, suffix="_en")
        image_ru = _resolve_image(task_id, body, meta)
        image_en = _resolve_en_image(task_id, body, image_ru)

        if not post_ru.is_file():
            print(f"ERROR: post file not found for {task_id}: {post_ru}")
            continue

        already_ru, already_en = _get_pub_status(task_id, body)
        if already_ru and (already_en or not post_en.is_file()):
            subprocess.run(
                [
                    HERMES_BIN,
                    "kanban",
                    "complete",
                    task_id,
                    "--summary",
                    "[DUPLICATE] Уже опубликовано в обоих каналах.",
                ],
                check=False,
            )
            print(f"SKIP_DUPLICATE_COMPLETED: {task_id}")
            if target_id:
                return
            continue

        if not already_ru:
            post_ru_plain = _strip_html(post_ru.read_text(encoding="utf-8"))
            matches = _find_suspicious_duplicates(cand["title"], post_ru_plain)
            if matches:
                print(
                    f"SUSPICIOUS_DUPLICATES_FOUND: {task_id} "
                    f"(count={len(matches)}, reasons={[m['match_reason'] for m in matches]})"
                )
                verdict, reason = _llm_judge_duplicate(cand["title"], post_ru_plain, matches)
                if verdict == "DUPLICATE":
                    subprocess.run(
                        [
                            HERMES_BIN,
                            "kanban",
                            "complete",
                            task_id,
                            "--summary",
                            f"[DUPLICATE] {reason}",
                        ],
                        check=False,
                    )
                    print(f"SKIP_SEMANTIC_DUPLICATE: {task_id} ({reason})")
                    if target_id:
                        return
                    continue
                if verdict == "ERROR":
                    print(f"WARN_DUPLICATE_JUDGE_ERROR: {task_id} ({reason}) — holding in queue")
                    if target_id:
                        return
                    continue
                print(f"JUDGE_APPROVED: {task_id} ({verdict}: {reason})")

        if image_ru and image_ru.is_file():
            print(f"IMAGE_ATTACHED: {task_id} -> {image_ru}")
        else:
            print(f"WARNING: no image found for {task_id}, publishing text-only")

        _sanitize_internal_links(post_ru, "ru")
        ok_ru = True if already_ru else _run_publish(task_id, post_ru, image_ru, "ru")
        if already_ru:
            print(f"SKIP_RU_ALREADY_PUBLISHED: {task_id}")

        ok_en = True
        if post_en.is_file():
            if already_en:
                print(f"SKIP_EN_ALREADY_PUBLISHED: {task_id}")
            else:
                _sanitize_internal_links(post_en, "en")
                ok_en = _run_publish(task_id, post_en, image_en, "en")
                if ok_en:
                    _send_reddit_draft(post_en, score)
        else:
            print(f"INFO: no EN post file found for {task_id} ({post_en}), skipping EN channel")

        if ok_ru and ok_en:
            subprocess.run(
                [
                    HERMES_BIN,
                    "kanban",
                    "complete",
                    task_id,
                    "--summary",
                    "Опубликовано publisher (RU + EN) после проверки дублей и ссылок.",
                ],
                check=False,
            )
            print(f"PUBLISHED_AND_COMPLETED: {task_id}")
            return
        else:
            subprocess.run(
                [
                    HERMES_BIN,
                    "kanban",
                    "block",
                    task_id,
                    f"Ошибка публикации в Telegram (ru={ok_ru}, en={ok_en})",
                ],
                check=False,
            )
            print(f"PUBLISH_PARTIAL_OR_FAILED: {task_id} (ru={ok_ru}, en={ok_en}) -> moved to blocked")
            if target_id:
                return
            continue

    print("NO_APPROVED_POSTS")


if __name__ == "__main__":
    main()
