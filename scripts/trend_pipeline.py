#!/usr/bin/env python3
import argparse
import datetime
import json
import os
import re
import shutil
import sqlite3
import subprocess
import urllib.error
import urllib.request
import uuid

DB_PATH = "/opt/hermes/data/editorial.db"
VENV_PY = "/opt/hermes/.venv-trends/bin/python"
HARVESTER = "/opt/hermes/scripts/trend_harvester.py"
PDF_RENDERER = "/opt/hermes/scripts/trend_pdf.py"
MAX_REVIEW_RETRIES = 2
MIN_PASS_SCORE = 7.5


def log(msg: str):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] [trend_pipeline] {msg}", flush=True)


def load_env_vars() -> dict[str, str]:
    env = dict(os.environ)
    for path in ("/opt/hermes/.env", "/root/.hermes/.env", "/opt/hermes/config/telegram.env"):
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return env


DOMAIN_HASHTAGS_RU = {
    "ai": "#что_по_трендам #ИИ",
    "space": "#что_по_трендам #космос",
    "robotics": "#что_по_трендам #робототехника",
}

DOMAIN_HASHTAGS_EN = {
    "ai": "#trends #AI",
    "space": "#trends #Space",
    "robotics": "#trends #Robotics",
}


def format_telegram_caption(raw_caption: str, domain: str, lang: str = "ru") -> str:
    text = (raw_caption or "").strip()
    text = re.sub(r"(?i)\s*[•|—-]?\s*(?:выпуск|issue)\s*[#№]?\s*\d+", "", text)
    text = re.sub(r"(?i)\s*#\d+\b", "", text)

    if lang == "en":
        tags = DOMAIN_HASHTAGS_EN.get(domain, "#trends")
        footer = f"\n\n{tags}" if "#trends" not in text.lower() else ""
    else:
        tags = DOMAIN_HASHTAGS_RU.get(domain, "#что_по_трендам")
        footer = f"\n\n{tags}" if "#что_по_трендам" not in text else ""

    max_body = 1024 - len(footer)
    if len(text) > max_body:
        text = text[: max_body - 1].rstrip() + "…"
    return text + footer


def deterministic_validate(clusters_path: str, report_path: str) -> list[str]:
    """Быстрая детерминированная проверка JSON, полей RU+EN, URL и лимитов."""
    errors = []
    if not os.path.exists(report_path):
        return ["Файл report.json не создан."]

    try:
        with open(report_path, "r", encoding="utf-8") as f:
            report = json.load(f)
        with open(clusters_path, "r", encoding="utf-8") as f:
            clusters = json.load(f)
    except Exception as e:
        return [f"Ошибка парсинга JSON: {e}"]

    main_vec = report.get("main_vector") or {}
    if not main_vec.get("headline"):
        errors.append("Отсутствует main_vector.headline (RU).")
    main_vec_en = report.get("main_vector_en") or {}
    if not main_vec_en.get("headline"):
        errors.append("Отсутствует main_vector_en.headline (EN).")

    caption = (report.get("telegram_caption") or "").strip()
    if len(caption) < 120:
        errors.append("Слишком короткий telegram_caption (< 120 символов).")
    if re.search(r"(?i)выпуск\s*[#№]?\s*\d+", caption):
        errors.append("В telegram_caption указан номер выпуска — его нужно убрать.")

    caption_en = (report.get("telegram_caption_en") or "").strip()
    if len(caption_en) < 120:
        errors.append("Слишком короткий telegram_caption_en (< 120 символов).")
    if re.search(r"(?i)issue\s*[#№]?\s*\d+", caption_en):
        errors.append("В telegram_caption_en указан номер выпуска — его нужно убрать.")

    if not (report.get("article_en") or {}).get("sections"):
        errors.append("Отсутствует английский разбор article_en.sections.")

    raw_clusters_text = json.dumps(clusters, ensure_ascii=False)
    report_urls = set(re.findall(r"https?://[^\s\"'<>]+", json.dumps(report, ensure_ascii=False)))

    for url in report_urls:
        url_clean = url.rstrip(".,)")
        if url_clean not in raw_clusters_text:
            try:
                req = urllib.request.Request(url_clean, headers={"User-Agent": "Mozilla/5.0"}, method="HEAD")
                with urllib.request.urlopen(req, timeout=10) as resp:
                    if resp.status >= 400:
                        errors.append(f"Недоступная ссылка из доп. поиска ({resp.status}): {url_clean}")
            except urllib.error.HTTPError as e:
                if e.code not in (403, 405):
                    errors.append(f"Битая ссылка ({e.code}): {url_clean}")
            except Exception:
                errors.append(f"Не удалось открыть ссылку: {url_clean}")

    return errors


def run_llm_reviewer(clusters_path: str, report_path: str, review_path: str, domain: str) -> dict:
    """Запускает агента-оценщика trend-reviewer и читает структурированный вердикт."""
    if os.path.exists(review_path):
        os.remove(review_path)

    prompt = (
        f"Оцени двуязычный черновик еженедельного отчёта трендов ({domain}, версии RU и EN) в файле {report_path}, "
        f"сверяя все факты, цифры, названия и выводы с исходными кластерами в {clusters_path}. "
        f"Сохрани строгий JSON-вердикт в {review_path} по формату из твоего SOUL.md."
    )
    subprocess.run(
        ["hermes", "-p", "trend-reviewer", "chat", "--oneshot", "-Q", "-q", prompt],
        check=True,
    )
    if not os.path.exists(review_path):
        raise RuntimeError(f"trend-reviewer did not produce {review_path}")

    with open(review_path, "r", encoding="utf-8") as f:
        return json.load(f)


def send_telegram_document(token: str, chat_id: str, pdf_path: str, caption: str) -> dict:
    boundary = f"----HermesBoundary{uuid.uuid4().hex}"
    filename = os.path.basename(pdf_path)
    with open(pdf_path, "rb") as f:
        pdf_bytes = f.read()

    parts = []
    for name, val in [("chat_id", str(chat_id)), ("parse_mode", "HTML"), ("caption", caption[:1024])]:
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{val}\r\n".encode("utf-8")
        )
    parts.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="document"; filename="{filename}"\r\n'
        f"Content-Type: application/pdf\r\n\r\n".encode("utf-8")
        + pdf_bytes
        + f"\r\n--{boundary}--\r\n".encode("utf-8")
    )
    body = b"".join(parts)

    url = f"https://api.telegram.org/bot{token}/sendDocument"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def commit_issue_to_db(clusters: dict, report: dict, review: dict | None = None):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    issue_num = clusters["issue_number"]
    domain = clusters["domain"]

    cur.execute(
        """
        INSERT OR REPLACE INTO trend_issues (
            issue_number, domain, window_from, window_to,
            main_trend_title, foundation_stack, telegram_text,
            article_json, status, published_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'published', datetime('now'))
        """,
        (
            issue_num,
            domain,
            clusters["window"]["from"],
            clusters["window"]["to"],
            report["main_vector"]["headline"],
            json.dumps(clusters.get("foundation_stack", []), ensure_ascii=False),
            report.get("telegram_caption", ""),
            json.dumps({"report": report, "review": review}, ensure_ascii=False),
        ),
    )

    row = cur.execute("SELECT cycle_order, current_index, issue_number FROM trend_cycle_state WHERE id = 1").fetchone()
    cycle_len = len(json.loads(row[0]))
    next_idx = (row[1] + 1) % cycle_len
    next_issue = row[2] + 1

    cur.execute(
        """
        UPDATE trend_cycle_state
        SET current_index = ?, issue_number = ?, updated_at = datetime('now')
        WHERE id = 1
        """,
        (next_idx, next_issue),
    )
    conn.commit()
    conn.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--domain", choices=["ai", "space", "robotics"], default=None)
    parser.add_argument("--skip-harvest", action="store_true", help="Использовать уже собранный clusters.json")
    parser.add_argument("--skip-analyst", action="store_true", help="Использовать уже готовый report.json")
    parser.add_argument("--skip-review", action="store_true", help="Пропустить LLM-оценщика")
    parser.add_argument("--dry-run", action="store_true", help="Не отправлять в Telegram, не сдвигать БД и не удалять папку")
    args = parser.parse_args()

    log("Start bilingual trend pipeline (RU + EN)")

    if args.skip_harvest:
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute("SELECT cycle_order, current_index, issue_number FROM trend_cycle_state WHERE id = 1").fetchone()
        conn.close()
        order = json.loads(row[0])
        domain = args.domain or order[row[1] % len(order)]
        issue_num = row[2]
        out_dir = f"/opt/hermes/tmp_trends/issue_{issue_num:02d}_{domain}"
        clusters_path = os.path.join(out_dir, "clusters.json")
        log(f"[1/5] Harvest skipped -> using {clusters_path}")
    else:
        log("[1/5] Running trend_harvester.py...")
        cmd = [VENV_PY, HARVESTER]
        if args.domain:
            cmd += ["--domain", args.domain]
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        info = json.loads(res.stdout.strip().splitlines()[-1])
        clusters_path = info["clusters_path"]
        domain = info["domain"]
        issue_num = info["issue_number"]
        out_dir = os.path.dirname(clusters_path)
        log(f"[1/5] Harvest complete -> domain={domain}, papers={info.get('total_papers')}")

    today_str = datetime.date.today().isoformat()
    report_path = os.path.join(out_dir, "report.json")
    review_path = os.path.join(out_dir, "review.json")
    pdf_path_ru = os.path.join(out_dir, f"SPAi2R_Trends_{domain}_{today_str}.pdf")
    pdf_path_en = os.path.join(out_dir, f"SA2R_Trends_{domain}_{today_str}_en.pdf")

    if args.skip_analyst and os.path.exists(report_path):
        log(f"[2/5] Analyst skipped -> using existing {report_path}")
    else:
        log(f"[2/5] Running trend-analyst agent ({domain}, RU + EN)...")
        prompt = (
            f"Прочитай {clusters_path} и строго по регламенту из SOUL.md (Фаза 1: выбор одного главного тренда; "
            f"Фаза 2: 2-3 поисковых запроса для живых объяснений и фактов) сформируй и сохрани ДВУЯЗЫЧНЫЙ (RU + EN) "
            f"JSON-отчёт в {report_path}. ВАЖНО: нигде в отчёте, telegram_caption и telegram_caption_en НЕ указывай номер выпуска."
        )
        subprocess.run(["hermes", "-p", "trend-analyst", "chat", "--oneshot", "-Q", "-q", prompt], check=True)
        if not os.path.exists(report_path):
            raise RuntimeError(f"trend-analyst did not produce {report_path}")
        log(f"[2/5] Analyst complete -> saved {report_path}")

    review_result = None
    if not args.skip_review:
        for attempt in range(1, MAX_REVIEW_RETRIES + 2):
            log(f"[3/5] Validating & reviewing bilingual report (attempt {attempt})...")
            det_errors = deterministic_validate(clusters_path, report_path)
            if det_errors:
                review_result = {
                    "passed": False,
                    "score": 0.0,
                    "issues": [{"type": "validation_error", "description": e} for e in det_errors],
                }
            else:
                review_result = run_llm_reviewer(clusters_path, report_path, review_path, domain)

            score = float(review_result.get("score", 0))
            passed = bool(review_result.get("passed")) and score >= MIN_PASS_SCORE
            log(f"[3/5] Review result: passed={passed}, score={score}/10")

            if passed:
                break

            if attempt > MAX_REVIEW_RETRIES:
                raise RuntimeError(
                    f"Отчёт не прошёл оценку качества после {MAX_REVIEW_RETRIES} доработок (score={score}): "
                    f"{json.dumps(review_result.get('issues', []), ensure_ascii=False)}"
                )

            issues_text = json.dumps(review_result.get("issues", []), ensure_ascii=False, indent=2)
            log("[3/5] Sending report back to trend-analyst for revision...")
            fix_prompt = (
                f"Оценщик качества отклонил черновик двуязычного отчёта в {report_path} (оценка {score}/10).\n"
                f"Исходные данные: {clusters_path}.\n"
                f"Замечания оценщика:\n{issues_text}\n\n"
                f"Исправь все указанные недочёты (в RU и EN секциях) в {report_path} строго по первоисточникам, "
                f"не добавляй номер выпуска и перезапиши {report_path}."
            )
            subprocess.run(["hermes", "-p", "trend-analyst", "chat", "--oneshot", "-Q", "-q", fix_prompt], check=True)
    else:
        log("[3/5] Review skipped")

    log(f"[4/5] Rendering RU & EN PDFs -> {pdf_path_ru}, {pdf_path_en}...")
    subprocess.run(
        [VENV_PY, PDF_RENDERER, "--clusters", clusters_path, "--report", report_path, "--out", pdf_path_ru, "--lang", "ru"],
        check=True,
    )
    subprocess.run(
        [VENV_PY, PDF_RENDERER, "--clusters", clusters_path, "--report", report_path, "--out", pdf_path_en, "--lang", "en"],
        check=True,
    )
    log(f"[4/5] PDFs ready (RU={os.path.getsize(pdf_path_ru)} B, EN={os.path.getsize(pdf_path_en)} B)")

    with open(clusters_path, "r", encoding="utf-8") as f:
        clusters = json.load(f)
    with open(report_path, "r", encoding="utf-8") as f:
        report = json.load(f)

    caption_ru = format_telegram_caption(report.get("telegram_caption", ""), domain, lang="ru")
    caption_en = format_telegram_caption(report.get("telegram_caption_en", ""), domain, lang="en")

    if args.dry_run:
        log("[5/5] Dry-run mode: skipping Telegram send and DB commit")
        print(json.dumps({
            "status": "DRY_RUN_OK",
            "domain": domain,
            "review_score": review_result.get("score") if review_result else None,
            "headline_ru": report["main_vector"]["headline"],
            "headline_en": report["main_vector_en"]["headline"],
            "telegram_caption_ru": caption_ru,
            "telegram_caption_en": caption_en,
            "pdf_path_ru": pdf_path_ru,
            "pdf_path_en": pdf_path_en,
        }, ensure_ascii=False, indent=2), flush=True)
        return

    env = load_env_vars()
    token = env.get("TELEGRAM_BOT_TOKEN")
    chat_id_ru = env.get("TELEGRAM_CHAT_ID")
    chat_id_en = env.get("TELEGRAM_CHAT_ID_EN")
    if not token or not chat_id_ru or not chat_id_en:
        raise RuntimeError("TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID or TELEGRAM_CHAT_ID_EN missing in environment/.env")

    log(f"[5/5] Sending RU PDF to {chat_id_ru}...")
    tg_resp_ru = send_telegram_document(token, chat_id_ru, pdf_path_ru, caption_ru)
    if not tg_resp_ru.get("ok"):
        raise RuntimeError(f"Telegram RU sendDocument failed: {tg_resp_ru}")

    log(f"[5/5] Sending EN PDF to {chat_id_en}...")
    tg_resp_en = send_telegram_document(token, chat_id_en, pdf_path_en, caption_en)
    if not tg_resp_en.get("ok"):
        raise RuntimeError(f"Telegram EN sendDocument failed: {tg_resp_en}")

    try:
        draft_html = os.path.join(out_dir, "reddit_trend_en.html")
        with open(draft_html, "w", encoding="utf-8") as f:
            f.write(caption_en)
        subprocess.run(
            ["python3", "/opt/hermes/scripts/reddit_draft.py", "--html-file", draft_html],
            check=False,
            timeout=30,
        )
    except Exception as e:
        log(f"[5/5] Warning: reddit_draft failed: {e}")

    commit_issue_to_db(clusters, report, review_result)
    shutil.rmtree(out_dir, ignore_errors=True)
    log(f"[5/5] Published bilingual ({domain}) to {chat_id_ru} & {chat_id_en}, DB updated, temp dir cleaned")
    print(json.dumps({
        "status": "PUBLISHED_OK",
        "domain": domain,
        "ru_msg_id": tg_resp_ru.get("result", {}).get("message_id"),
        "en_msg_id": tg_resp_en.get("result", {}).get("message_id"),
    }, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
