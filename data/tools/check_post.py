import sys, os, re, html.parser

path = sys.argv[1]
text = open(path, encoding="utf-8").read().strip()
max_chars = int(os.getenv("POST_MAX_CHARS", "1600"))
chars = len(text)
visible = len(re.sub(r"<[^>]+>", "", text))
print(f"Символов (HTML): {chars}/{max_chars}; видимых: {visible}")


class TagValidator(html.parser.HTMLParser):
    ALLOWED = {'b', 'strong', 'i', 'em', 'u', 'ins', 's', 'strike', 'del', 'code', 'pre', 'a'}

    def __init__(self):
        super().__init__()
        self.stack = []
        self.errors = []

    def handle_starttag(self, tag, attrs):
        if tag not in self.ALLOWED:
            self.errors.append(f'Недопустимый тег <{tag}>')
        self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack:
            self.errors.append(f'Лишний закрывающий </{tag}>')
        elif self.stack[-1] != tag:
            self.errors.append(f'Нарушен порядок: ждали </{self.stack[-1]}>, получен </{tag}>')
        else:
            self.stack.pop()


v = TagValidator()
v.feed(text)
if v.stack:
    v.errors.append(f'Незакрытые теги: {v.stack}')
if visible > 1024:
    v.errors.append(f'Видимый текст превышает caption-лимит на {visible - 1024} знаков')
if chars > max_chars:
    v.errors.append(f'Превышен лимит на {chars - max_chars} знаков')

if v.errors:
    print('FAIL:', '; '.join(v.errors))
    sys.exit(1)
print('OK: Текст укладывается в лимит и HTML валиден.')
