---
name: text-linter
description: "Проверяй длину текста и валидность Telegram HTML."
---

# Text Linter

Используй для проверки черновика поста перед сдачей на ревью или перед публикацией в Telegram.

## Строгий регламент проверки
1. **НЕ передавай HTML-текст аргументом в `python3 -c "..."`** — кавычки внутри `<a href="...">` и переносы строк ломают синтаксис bash.
2. **НЕ используй heredoc (`<<EOF`) и общий `/tmp/post.html`** — сохрани HTML-текст поста через `write_file` в уникальный файл тикета `/opt/hermes/data/posts/<TASK_ID>.html`.
3. Запусти готовый CLI-валидатор:

```bash
python3 /opt/hermes/scripts/lint_post.py "/opt/hermes/data/posts/<TASK_ID>.html"
```

Скрипт автоматически:

подтянет актуальный лимит POST_MAX_CHARS из /opt/hermes/config/telegram.env;

проверит баланс и вложенность разрешённых Telegram HTML-тегов (<b>, <strong>, <i>, <em>, <u>, <ins>, <s>, <strike>, <del>, <code>, <pre>, <a href="...">, <tg-spoiler>, <blockquote>);

проверит отсутствие неэкранированных < и > в обычном тексте;

выведет LINT_OK либо точный список ошибок (LINT_FAILED).