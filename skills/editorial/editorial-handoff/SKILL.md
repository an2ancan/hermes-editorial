---
name: editorial-handoff
description: Передача карточки конвейера следующему профилю в ready
---

# Editorial Handoff (передача задачи по конвейеру)

Воркерам доски `editorial` недоступен инструмент `kanban_assign` (он скрыт ядром для запущенных воркеров), а `kanban_request_changes` возвращает тикет обратно предыдущему исполнителю.

Чтобы передать одобренную карточку следующему участнику конвейера (`info-summarizer` -> `fact-checker` -> `post-writer` -> `final-redactor`), выполни в терминале команду:

```bash
python3 /opt/hermes/scripts/kanban_handoff.py \
  --task-id "<TASK_ID>" \
  --to "<NEXT_PROFILE>" \
  --author "<YOUR_PROFILE>" \
  --comment "<Краткий итог проверки / передачи>"