#!/usr/bin/env python3
import argparse
import html
import json
import os
import re
import urllib.request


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


def tg_html_to_reddit_md(raw_html: str) -> tuple[str, str, str]:
    text = raw_html.strip()

    urls = re.findall(r'href="(https?://[^"]+)"', text)
    source_url = next((u for u in urls if "t.me/" not in u), urls[0] if urls else "")

    m_title = re.search(r"<b>(.*?)</b>", text, flags=re.S)
    title = html.unescape(re.sub(r"<[^>]+>", "", m_title.group(1))).strip() if m_title else "Untitled"

    md = text
    md = re.sub(r'<a\s+href="([^"]+)">(.*?)</a>', r"\2: \1", md, flags=re.S)
    md = re.sub(r"<b>(.*?)</b>", r"**\1**", md, flags=re.S)
    md = re.sub(r"<i>(.*?)</i>", r"*\1*", md, flags=re.S)
    md = re.sub(r"<code>(.*?)</code>", r"`\1`", md, flags=re.S)
    md = re.sub(r"<[^>]+>", "", md)
    md = html.unescape(md)

    lines = [ln for ln in md.splitlines() if not re.match(r"^\s*(#\w+\s*)+$", ln)]
    # Убираем дубль заголовка в первой непустой строке тела
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and lines[0].strip().strip("*").strip() == title:
        lines.pop(0)
        while lines and not lines[0].strip():
            lines.pop(0)

    md = "\n".join(lines).strip()
    return title, source_url, md


def suggest_subreddits(text: str) -> list[str]:
    low = text.lower()
    subs = ["r/SpaceAITwoRobots"]
    if any(k in low for k in ("robot", "manipulation", "humanoid", "vla", "gripper", "quadruped", "ros2", "actuator")):
        subs.append("r/robotics")
    if any(k in low for k in ("space", "nasa", "esa", "quasar", "telescope", "orbit", "lunar", "mars", "rocket", "jwst")):
        subs.extend(["r/space", "r/Spaceflight"])
    if any(k in low for k in ("llm", "vlm", "weights", "quantiz", "gguf", "qwen", "llama", "deepseek", "benchmark", "inference")):
        subs.append("r/LocalLLaMA")
    elif any(k in low for k in ("arxiv", "neural", "transformer", "reinforcement", "diffusion", "machine learning")):
        subs.append("r/MachineLearning")
    if any(k in low for k in ("linux", "kernel", "ebpf", "systemd")):
        subs.append("r/linux")
    if any(k in low for k in ("webassembly", "wasm")):
        subs.append("r/WebAssembly")
    elif any(k in low for k in ("compiler", "rust", "open-source", "github", "emulator", "filesystem")):
        subs.append("r/programming")
    return list(dict.fromkeys(subs))


def send_tg_message(token: str, chat_id: str, text: str):
    payload = json.dumps({
        "chat_id": str(chat_id),
        "text": text[:4096],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description="Send Reddit draft to Telegram DM")
    parser.add_argument("--html-file", required=True, help="Путь к <TASK_ID>_en.html")
    parser.add_argument("--score", type=float, default=0.0, help="Score тикета (опционально)")
    parser.add_argument("--min-score", type=float, default=0.0, help="Порог Score для отправки (0 = слать всё)")
    args = parser.parse_args()

    if args.min_score > 0 and args.score < args.min_score:
        print(json.dumps({"status": "SKIPPED_LOW_SCORE", "score": args.score}))
        return

    with open(args.html_file, "r", encoding="utf-8") as f:
        raw_html = f.read()

    title, source_url, md_body = tg_html_to_reddit_md(raw_html)
    subs = suggest_subreddits(title + "\n" + md_body)

    msg = (
        f"🟠 <b>Reddit Draft</b>" + (f" (Score: {args.score:.2f})" if args.score else "") + "\n"
        f"<b>Subreddits:</b> {', '.join(subs)}\n"
        f"<b>Title:</b> <code>{html.escape(title)}</code>\n"
        + (f"<b>Link:</b> {html.escape(source_url)}\n" if source_url else "")
        + f"\n<b>Body / First Comment (Markdown):</b>\n"
        f"<pre>{html.escape(md_body[:3200])}</pre>"
    )

    env = load_env_vars()
    token = env.get("TELEGRAM_BOT_TOKEN")
    admin_id = env.get("TELEGRAM_ADMIN_CHAT_ID")
    if not token or not admin_id:
        raise SystemExit("ERROR: TELEGRAM_BOT_TOKEN or TELEGRAM_ADMIN_CHAT_ID missing")

    res = send_tg_message(token, admin_id, msg)
    if not res.get("ok"):
        raise SystemExit(f"ERROR: Telegram sendMessage failed: {res}")

    print(json.dumps({"status": "DRAFT_SENT", "subreddits": subs, "title": title}, ensure_ascii=False))


if __name__ == "__main__":
    main()
