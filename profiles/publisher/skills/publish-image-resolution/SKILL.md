---
name: publish-image-resolution
category: devops
description: Fix publish pipeline to follow task-id refs in body.
---

# Hermes Publisher: image/post resolution for fix tasks

## Use when
Publishing a kanban post task via /opt/hermes/scripts/publish_next_approved.py where the task may be a FIX/UPDATE task that references an original task id in its body (pattern `t_[0-9a-f]{6,}`).

## Why it matters
FIX tasks carry a NEW task id (e.g. t_26c0f7dc) but their body references the ORIGINAL task (e.g. t_87edbf77). The image/post files are named after the ORIGINAL task. A naive `{task_id}.png` lookup fails -> post is published without a picture.

## Resolution order implemented in publish_next_approved.py
1. `meta.image_path` (from result JSON) if the file exists.
2. Own task image: `{task_id}.{ext}` for ext in [".png", ".jpg", ".jpeg", ".webp", ".gif"].
3. Referenced task ids from body (regex `\bt_[0-9a-f]{6,}\b`), skipping the task itself. First found wins.

Post file resolution mirrors this: own `{task_id}.html`, then meta post_html, then referenced `{ref}.html`.

## Key files
- /opt/hermes/scripts/publish_next_approved.py
- /opt/hermes/scripts/publish_telegram.py
- /opt/hermes/data/posts/<task_id>.html
- /opt/hermes/data/images/<task_id>.<ext>

## Lesson
Always resolve task artifacts (post HTML / image) by task id AND by task-id references found in the task body, because fix/handoff tasks get new ids while carrying forward references to the original task.