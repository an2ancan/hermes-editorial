---
name: editorial-sources
description: "Получай и обновляй список источников через базу данных."
---

# Editorial Sources

Используй для получения и обновления источников в базе `editorial.db`.
## 1. Получить активные источники

    # Случайная выборка для планового обхода (20 первоисточников + 8 радара):
    python3 /opt/hermes/scripts/memory_tool.py get-sources --sample 20,8

    # Все источники:
    python3 /opt/hermes/scripts/memory_tool.py get-sources

    # Фильтр по категории (ai_us, ai_cn, robotics_us, robotics_cn, space, science, tech_hardware, benchmarks, markets, media_triggers, digests, social_x):
    python3 /opt/hermes/scripts/memory_tool.py get-sources --category robotics_us

## 2. Добавить новый проверенный источник

    python3 /opt/hermes/scripts/memory_tool.py add-source "<Название>" "<URL_или_search:запрос>" --category "<категория>"

## 3. Обновить URL существующего источника (например, при 404 или переходе на search:)

    python3 /opt/hermes/scripts/memory_tool.py update-source "<Название_или_старый_URL>" "<Новый_URL>"