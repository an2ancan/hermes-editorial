---
name: telegram-publisher
description: "Публикуй пост в канал @ai_and_robots и сохраняй в БД."
---

# Telegram Publisher

Инструмент шеф-редактора для финальной публикации проверенного поста.

## Отправка и запись в базу
1. Сохрани финальный HTML-текст поста в файл `/opt/hermes/data/last_post.html` с помощью инструмента `write_file`.
2. Выполни в терминале команду, передав ID задачи и путь к этому файлу:
```bash
python3 /opt/hermes/scripts/publish_telegram.py "<TASK_ID>" "/opt/hermes/data/last_post.html" "<IMAGE_PATH>"
```

Если иллюстрации нет, третий аргумент можно не передавать)