import argparse
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ALLOWED_TAGS = {
    "b",
    "strong",
    "i",
    "em",
    "u",
    "ins",
    "s",
    "strike",
    "del",
    "code",
    "pre",
    "a",
    "tg-spoiler",
    "blockquote",
}

UNEXPECTED_SCRIPT_RE = re.compile(
    r"[\u1100-\u11FF\u3130-\u318F\uAC00-\uD7AF"  # Hangul
    r"\u4E00-\u9FFF\u3040-\u30FF"  # CJK + Kana
    r"\u0600-\u06FF"  # Arabic
    r"\u0590-\u05FF"  # Hebrew
    r"\u0900-\u097F"  # Devanagari
    r"\u0E00-\u0E7F]+"  # Thai
)

METRIC_RE = re.compile(
    r"(?<![a-zA-Z0-9_])\d+(?:[.,]\d+)?\s*(?:%|×|x\b)", re.IGNORECASE
)

STANDALONE_NUMBER_RE = re.compile(
    r"(?<![a-zA-Zа-яА-Я0-9_.\-/])\d+(?:[.,]\d+)?"
)
YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")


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
            self.errors.append(
                f"Нарушена вложенность: ожидался </{top}>, встречен </{tag}>"
            )

    def handle_data(self, data):
        if "<" in data or ">" in data:
            self.errors.append(
                f"Неэкранированный символ '<' или '>' в тексте (замени на &lt; / &gt;): {data.strip()[:60]!r}"
            )
        self.text_parts.append(data)


def extract_metrics(visible_text: str) -> set[str]:
    out = set()
    for m in METRIC_RE.findall(visible_text):
        norm = re.sub(r"\s+", "", m).replace(",", ".").replace("×", "x").lower()
        out.add(norm)
    return out


def count_standalone_numbers(visible_text: str) -> list[str]:
    nums = []
    for tok in STANDALONE_NUMBER_RE.findall(visible_text):
        if YEAR_RE.match(tok):
            continue
        nums.append(tok)
    return nums


def validate_single(
    html_path: Path, max_chars: int, max_numbers: int = 6
) -> tuple[list[str], str, int, int]:
    if not html_path.exists():
        return [f"Файл не найден: {html_path}"], "", 0, 0

    raw_html = html_path.read_text(encoding="utf-8").strip()
    v = TgHTMLValidator()
    v.feed(raw_html)
    if v.stack:
        v.errors.append(f"Незакрытые теги: {v.stack}")

    visible_text = "".join(v.text_parts)
    visible_len = len(visible_text)
    raw_len = len(raw_html)

    if visible_len > max_chars:
        v.errors.append(
            f"Превышен лимит видимых символов ({html_path.name}): {visible_len} > {max_chars}"
        )

    stray = UNEXPECTED_SCRIPT_RE.findall(visible_text)
    if stray:
        sample = ", ".join(repr(s) for s in stray[:5])
        v.errors.append(
            f"Обнаружены посторонние символы алфавита ({html_path.name}): {sample}"
        )

    if max_numbers > 0:
        nums = count_standalone_numbers(visible_text)
        if len(nums) > max_numbers:
            v.errors.append(
                f"Перегруз цифрами ({html_path.name}): найдено {len(nums)} > {max_numbers} "
                f"({', '.join(nums[:8])}). Оставь 3–4 опорных числа, остальное переведи в слова."
            )

    return v.errors, visible_text, visible_len, raw_len


def resolve_max_chars(explicit: int | None) -> int:
    if explicit is not None:
        return explicit
    env_file = Path("/opt/hermes/config/telegram.env")
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("POST_MAX_CHARS="):
                return int(line.split("=", 1)[1].strip().strip("\"'"))
    return 1024


def main():
    parser = argparse.ArgumentParser(
        description="Validate Telegram HTML post and optional RU/EN pair"
    )
    parser.add_argument("html_path", help="Path to primary HTML post")
    parser.add_argument(
        "max_chars", nargs="?", type=int, default=None, help="Optional max visible chars"
    )
    parser.add_argument(
        "--pair", default=None, help="Optional paired translation HTML path for metric cross-check"
    )
    parser.add_argument(
        "--max-numbers",
        type=int,
        default=6,
        help="Max standalone numbers allowed in visible text (0 = disable)",
    )
    args = parser.parse_args()

    max_chars = resolve_max_chars(args.max_chars)
    primary_path = Path(args.html_path)
    errors, visible_primary, vlen, rlen = validate_single(
        primary_path, max_chars, max_numbers=args.max_numbers
    )
    print(f"VISIBLE_CHARS: {vlen} / {max_chars} | RAW_HTML_CHARS: {rlen}")

    if args.pair:
        pair_path = Path(args.pair)
        pair_errors, visible_pair, pvlen, prlen = validate_single(
            pair_path, max_chars, max_numbers=args.max_numbers
        )
        print(f"PAIR_VISIBLE_CHARS ({pair_path.name}): {pvlen} / {max_chars} | RAW_HTML_CHARS: {prlen}")
        errors.extend(pair_errors)

        if not any("Файл не найден" in e for e in errors):
            m1 = extract_metrics(visible_primary)
            m2 = extract_metrics(visible_pair)
            if m1 != m2:
                only_1 = sorted(m1 - m2)
                only_2 = sorted(m2 - m1)
                errors.append(
                    f"Расхождение ключевых метрик (%/x) между {primary_path.name} и {pair_path.name}: "
                    f"только в {primary_path.name}={only_1}, только в {pair_path.name}={only_2}"
                )

    if errors:
        print("LINT_FAILED:")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)

    print("LINT_OK")


if __name__ == "__main__":
    main()
