import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ALLOWED_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "pre", "a", "tg-spoiler", "blockquote"}


class TgHTMLValidator(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.errors = []
        self.text_parts = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t not in ALLOWED_TAGS:
            self.errors.append(f"Недопустимый тег Telegram: <{tag}>")
        if t == "a":
            href = dict(attrs).get("href", "")
            if not href.startswith(("http://", "https://", "tg://")):
                self.errors.append(f"Некорректный href у <a>: {href!r}")
        self.stack.append(t)

    def handle_endtag(self, tag):
        t = tag.lower()
        if not self.stack:
            self.errors.append(f"Лишний закрывающий тег </{tag}>")
            return
        top = self.stack.pop()
        if top != t:
            self.errors.append(f"Нарушена вложенность: ожидался </{top}>, встречен </{tag}>")

    def handle_data(self, data):
        if "<" in data or ">" in data:
            self.errors.append(f"Неэкранированный символ '<' или '>' в тексте (замени на &lt; / &gt;): {data.strip()[:60]!r}")
        self.text_parts.append(data)


def main():
    if len(sys.argv) < 2:
        print("Usage: python3 /opt/hermes/scripts/lint_post.py <path_to_html> [max_chars]", file=sys.stderr)
        sys.exit(2)

    html_path = Path(sys.argv[1])
    if not html_path.exists():
        print(f"ERROR: файл не найден: {html_path}", file=sys.stderr)
        sys.exit(1)

    max_chars = 1024
    env_file = Path("/opt/hermes/config/telegram.env")
    if len(sys.argv) >= 3:
        max_chars = int(sys.argv[2])
    elif env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("POST_MAX_CHARS="):
                max_chars = int(line.split("=", 1)[1].strip().strip("\"'"))

    raw_html = html_path.read_text(encoding="utf-8").strip()
    v = TgHTMLValidator()
    v.feed(raw_html)
    if v.stack:
        v.errors.append(f"Незакрытые теги: {v.stack}")

    visible_len = len("".join(v.text_parts))
    raw_len = len(raw_html)

    print(f"VISIBLE_CHARS: {visible_len} / {max_chars} | RAW_HTML_CHARS: {raw_len}")
    if visible_len > max_chars:
        v.errors.append(f"Превышен лимит видимых символов: {visible_len} > {max_chars}")

    if v.errors:
        print("LINT_FAILED:")
        for e in v.errors:
            print(f"  - {e}")
        sys.exit(1)

    print("LINT_OK")


if __name__ == "__main__":
    main()
