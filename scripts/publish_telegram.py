#!/usr/bin/env python3
import os
import re
import sys
import json
import uuid
import argparse
import sqlite3
import mimetypes
import urllib.request
from pathlib import Path

def load_env_file(filepath: str):
    p = Path(filepath)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip("'").strip('"')
        if k and k not in os.environ:
            os.environ[k] = v

load_env_file("/opt/hermes/config/telegram.env")
load_env_file("/opt/hermes/.env")

def get_kanban_task_meta(task_id: str):
    kanban_db = Path("/root/.hermes/kanban/boards/editorial/kanban.db")
    if not kanban_db.exists():
        return f"Post {task_id}", "", None
    try:
        with sqlite3.connect(str(kanban_db)) as conn:
            cur = conn.cursor()
            cols = [row[1] for row in cur.execute("PRAGMA table_info(tasks)").fetchall()]
            desc_col = "description" if "description" in cols else ("body" if "body" in cols else None)
            if not desc_col:
                return f"Post {task_id}", "", None
            row = cur.execute(f"SELECT title, {desc_col} FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return f"Post {task_id}", "", None
            raw_title, body = row[0] or f"Post {task_id}", row[1] or ""
            score_match = re.search(r"\[Score:\s*([0-9]+(?:\.[0-9]+)?)\]", raw_title, re.IGNORECASE)
            if not score_match:
                score_match = re.search(r"Score\s*:\s*([0-9]+(?:\.[0-9]+)?)", body, re.IGNORECASE)
            score_total = float(score_match.group(1)) if score_match else None
            clean_title = re.sub(r"^\[Score:\s*[\d.]+\]\s*", "", raw_title).strip()
            url_match = re.search(r"\*\*URL:\*\*\s*(https?://\S+)", body)
            if not url_match:
                url_match = re.search(r"https?://\S+", body)
            source_url = url_match.group(1) if (url_match and url_match.lastindex) else (url_match.group(0) if url_match else "")
            return clean_title, source_url.rstrip(".,)"), score_total
    except Exception:
        return f"Post {task_id}", "", None

def send_photo_multipart(token: str, chat_id: str, caption: str, image_path: Path):
    boundary = f"----HermesBoundary{uuid.uuid4().hex}"
    mime_type = mimetypes.guess_type(str(image_path))[0] or "image/png"
    fields = {
        "chat_id": chat_id,
        "caption": caption,
        "parse_mode": "HTML",
        "show_caption_above_media": "false"
    }
    body = bytearray()
    for k, v in fields.items():
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(f'Content-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8"))

    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(f'Content-Disposition: form-data; name="photo"; filename="{image_path.name}"\r\n'.encode("utf-8"))
    body.extend(f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8"))
    body.extend(image_path.read_bytes())
    body.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendPhoto",
        data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        return json.loads(resp.read().decode("utf-8"))

def send_text_message(token: str, chat_id: str, text: str):
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": False
        }).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))

def main():
    parser = argparse.ArgumentParser(description="Publish post to Telegram and update editorial.db")
    parser.add_argument("task_id", help="Kanban task ID")
    parser.add_argument("html_file_or_text", help="Path to HTML file or raw text")
    parser.add_argument("image_path", nargs="?", default="", help="Optional path to image")
    parser.add_argument("--lang", choices=["ru", "en"], default="ru", help="Target language channel (ru or en)")
    args = parser.parse_args()

    task_id = args.task_id.strip()
    arg2 = args.html_file_or_text
    text = Path(arg2).read_text(encoding="utf-8").strip() if Path(arg2).is_file() else arg2.strip()
    image_path = Path(args.image_path.strip()) if args.image_path.strip() else None

    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if args.lang == "en":
        channel = os.getenv("TELEGRAM_CHAT_ID_EN", "@sa2r_eng").strip()
    else:
        channel = os.getenv("TELEGRAM_CHAT_ID", "@ai_and_robots").strip()

    db_path = "/opt/hermes/data/editorial.db"

    if not token:
        print("ОШИБКА: Не найден TELEGRAM_BOT_TOKEN в /opt/hermes/config/telegram.env")
        sys.exit(1)

    plain_len = len(re.sub(r"<[^>]+>", "", text))

    try:
        if image_path and image_path.is_file() and plain_len <= 1024:
            res = send_photo_multipart(token, channel, text, image_path)
            mode = "sendPhoto"
        else:
            if image_path and image_path.is_file() and plain_len > 1024:
                print(f"ПРЕДУПРЕЖДЕНИЕ [{args.lang}]: Длина текста {plain_len} > 1024, отправляю без фото через sendMessage.")
            res = send_text_message(token, channel, text)
            mode = "sendMessage"
    except Exception as e:
        print(f"ОШИБКА СЕТИ TELEGRAM [{args.lang}]: {e}")
        sys.exit(1)

    if not res.get("ok"):
        print(f"ОШИБКА TELEGRAM API [{args.lang}]:", res)
        sys.exit(1)

    msg_id = res["result"]["message_id"]
    clean_chat = str(channel).lstrip("@")
    tg_url = f"https://t.me/{clean_chat}/{msg_id}" if not str(channel).startswith("-100") else f"https://t.me/c/{str(channel)[4:]}/{msg_id}"
    title, source_url, score_total = get_kanban_task_meta(task_id)
    item_id = source_url if source_url else task_id

    with sqlite3.connect(db_path) as conn:
        cur = conn.cursor()
        if args.lang == "en":
            cur.execute("""
                INSERT INTO editorial_items (id, title, summary, score_total, telegram_published_en, telegram_post_url_en, telegram_message_id_en, telegram_text_en)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = CASE WHEN editorial_items.title IS NULL OR editorial_items.title = '' THEN excluded.title ELSE editorial_items.title END,
                    score_total = COALESCE(excluded.score_total, editorial_items.score_total),
                    telegram_published_en = 1,
                    telegram_post_url_en = excluded.telegram_post_url_en,
                    telegram_message_id_en = excluded.telegram_message_id_en,
                    telegram_text_en = excluded.telegram_text_en
            """, (item_id, title, text[:250], score_total, tg_url, msg_id, text))
        else:
            cur.execute("""
                INSERT INTO editorial_items (id, title, summary, score_total, telegram_published, telegram_post_url, telegram_message_id, telegram_text)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = CASE WHEN editorial_items.title IS NULL OR editorial_items.title = '' THEN excluded.title ELSE editorial_items.title END,
                    score_total = COALESCE(excluded.score_total, editorial_items.score_total),
                    telegram_published = 1,
                    telegram_post_url = excluded.telegram_post_url,
                    telegram_message_id = excluded.telegram_message_id,
                    telegram_text = excluded.telegram_text
            """, (item_id, title, text[:250], score_total, tg_url, msg_id, text))
        conn.commit()

    print(f"SUCCESS [{args.lang}] ({mode}): Пост опубликован: {tg_url} | БД обновлена (id={item_id})")

if __name__ == "__main__":
    main()
