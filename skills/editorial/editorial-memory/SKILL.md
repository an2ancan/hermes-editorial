---
name: editorial-memory
description: "Проверяй дубликаты."
---

# Editorial Memory

## 1. Проверка на дубликат (для Collector)
Перед созданием тикета выполни две проверки в базе `editorial.db`:

1. **По точной ссылке / DOI:**

    python3 /opt/hermes/scripts/memory_tool.py check "<URL_ИЛИ_DOI>"

Если `"exists": true` — эта публикация уже освещалась, тикет создавать нельзя.

2. **По теме / названию модели или проекта** (если релиз мог выйти на другом домене, например arXiv vs блог компании):

    python3 /opt/hermes/scripts/memory_tool.py search "<Название_модели_или_проекта>"

- Если в `matches` найдена **та же самая публикация** под другим URL — отсей как дубликат.
- Если это **новый этап или значимое обновление** (новая версия модели, свежие бенчмарки, релиз кода после раннего анонса) — материал считается новым и допускается до скоринга.

## 2. Поиск контекста для перелинковки (для Writer)
Чтобы сослаться на прошлый пост канала по теме:

    python3 /opt/hermes/scripts/memory_tool.py search "<Ключевое_слово>"

## 3. Проверка и сброс удаленных постов (для Fact-Checker)
Если в конспекте есть ссылка на прошлый пост канала (`https://t.me/ai_and_robots/<msg_id>`):

    curl -sL "https://t.me/ai_and_robots/<msg_id>?embed=1" | grep -q "tgme_widget_message_text" && echo "EXISTS" || echo "DELETED"

Если пост удален (`DELETED`), сними отметку о публикации в БД:

    python3 /opt/hermes/scripts/memory_tool.py unpublish <msg_id>