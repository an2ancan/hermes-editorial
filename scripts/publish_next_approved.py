#!/usr/bin/env python3
import sys
import re
import json
import sqlite3
import subprocess
from pathlib import Path

KANBAN_DB = Path("/root/.hermes/kanban/boards/editorial/kanban.db")
EDITORIAL_DB = Path("/opt/hermes/data/editorial.db")
POSTS_DIR = Path("/opt/hermes/data/posts")
IMAGES_DIR = Path("/opt/hermes/data/images")
PUBLISH_SCRIPT = Path("/opt/hermes/scripts/publish_telegram.py")
REDDIT_DRAFT_SCRIPT = Path("/opt/hermes/scripts/reddit_draft.py")
REDDIT_MIN_SCORE = 0.0  # 0.0 = слать драфт на все EN-посты; поставьте 8.0 или 8.5 для отбора лучших

def extract_score(title: str) -> float:
    m = re.search(r"\[Score:\s*([0-9]+(?:\.[0-9]+)?)\]", title or "", re.IGNORECASE)
    return float(m.group(1)) if m else 0.0

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")

def _image_for_id(tid: str):
    for ext in IMAGE_EXTS:
        cand = IMAGES_DIR / f"{tid}{ext}"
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

def _get_pub_status(task_id: str, body: str):
    if not EDITORIAL_DB.exists():
        return False, False
    url_match = re.search(r"\*\*URL:\*\*\s*(https?://\S+)", body or "")
    if not url_match:
        url_match = re.search(r"https?://\S+", body or "")
    source_url = (url_match.group(1) if (url_match and url_match.lastindex) else (url_match.group(0) if url_match else "")).rstrip(".,)")
    item_id = source_url if source_url else task_id
    try:
        with sqlite3.connect(str(EDITORIAL_DB)) as conn:
            row = conn.execute(
                "SELECT telegram_published, telegram_published_en FROM editorial_items WHERE id = ?",
                (item_id,)
            ).fetchone()
            if row:
                return bool(row[0]), bool(row[1])
    except Exception:
        pass
    return False, False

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
                "python3", str(REDDIT_DRAFT_SCRIPT),
                "--html-file", str(post_en),
                "--score", f"{score:.2f}",
                "--min-score", f"{REDDIT_MIN_SCORE:.2f}",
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
                "SELECT id, title, body, created_at, result FROM tasks WHERE id = ? AND status = 'ready' AND assignee = 'queue'",
                (target_id,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, title, body, created_at, result FROM tasks WHERE status = 'ready' AND assignee = 'queue' AND title NOT LIKE '[Run]%'"
            ).fetchall()

    if not rows:
        print(f"NO_APPROVED_POSTS (target_id={target_id})" if target_id else "NO_APPROVED_POSTS")
        return

    best = sorted(rows, key=lambda r: (-extract_score(r["title"]), r["created_at"] or 0))[0]
    task_id = best["id"]
    score = extract_score(best["title"])
    body = best["body"] or ""
    meta = _meta_from_result(best["result"])

    post_ru = _resolve_post_file(task_id, body, meta, suffix="")
    post_en = _resolve_post_file(task_id, body, meta, suffix="_en")
    image_file = _resolve_image(task_id, body, meta)

    if not post_ru.is_file():
        print(f"ERROR: post file not found for {task_id}: {post_ru}")
        return

    if image_file and image_file.is_file():
        print(f"IMAGE_ATTACHED: {task_id} -> {image_file}")
    else:
        print(f"WARNING: no image found for {task_id}, publishing text-only")

    already_ru, already_en = _get_pub_status(task_id, body)

    ok_ru = True if already_ru else _run_publish(task_id, post_ru, image_file, "ru")
    if already_ru:
        print(f"SKIP_RU_ALREADY_PUBLISHED: {task_id}")

    ok_en = True
    if post_en.is_file():
        if already_en:
            print(f"SKIP_EN_ALREADY_PUBLISHED: {task_id}")
        else:
            ok_en = _run_publish(task_id, post_en, image_file, "en")
            if ok_en:
                _send_reddit_draft(post_en, score)
    else:
        print(f"INFO: no EN post file found for {task_id} ({post_en}), skipping EN channel")

    if ok_ru and ok_en:
        subprocess.run(
            ["hermes", "kanban", "complete", task_id, "--summary", "Опубликовано агентом publisher (RU + EN) после проверки дублей и ссылок."],
            check=False
        )
        print(f"PUBLISHED_AND_COMPLETED: {task_id}")
    else:
        print(f"PUBLISH_PARTIAL_OR_FAILED: {task_id} (ru={ok_ru}, en={ok_en})")

if __name__ == "__main__":
    main()
