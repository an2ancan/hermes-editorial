---
name: telegram-publisher
description: Publish one post per launch to Telegram channel.
category: publishing
version: 1.0
author: publisher-agent
license: MIT
metadata:
  hermes:
    tags:
      - telegram
      - publish
      - editorial
    related_skills: []
---

# Telegram Channel Publisher — Class-Level Skill

Purpose: Publish exactly one vetted post per launch to @ai_and_robots (RU) and @sa2r_eng (EN), with duplicate and internal-link checks before publishing.

## When to Use

Use this skill when the publisher profile needs to release a post to @ai_and_robots (RU) and @sa2r_eng (EN): candidates sit in kanban board `editorial` with `status=ready`, `assignee=queue`, and must pass duplicate checks, internal-link validation, and image-resolution before a single post is published via `publish_next_approved.py`.

## Always-on rules

- Publish **exactly 1 post per launch** — never more.
- Publication goes strictly through `publish_next_approved.py <TASK_ID>`. Never call Telegram `sendMessage`/`sendPhoto` directly.
- Before publishing, run duplicate detection against `/opt/hermes/data/editorial.db` using `memory_tool.py search "<theme keywords>"` and the last-40-published SQL query.
- Before publishing, verify all internal links `https://t.me/ai_and_robots/<msg_id>` exist in `editorial.db` with `telegram_published = 1`; replace unmatched `<a>` tags with plain anchor text.
- Before publishing, confirm both post files exist: `/opt/hermes/data/posts/<TASK_ID>.html` (RU) and `/opt/hermes/data/posts/<TASK_ID>_en.html` (EN). A missing EN file makes `publish_next_approved.py` skip `@sa2r_eng` while leaving `ok_en = True`, so the task can complete as `done` with EN unpublished. Verify EN separately via `telegram_published_en = 1` in `editorial.db`.
- Do not publish a duplicate of an already-released event unless it adds genuinely new continuation.
- Filter out `[Run]` service tasks from candidates.

## Procedure (in order)

1. `kanban_list(board="editorial", status="ready", assignee="queue", limit=50)` — get candidates.
2. Sort by `[Score: X.XX]` descending (tie: earlier `created_at` wins). Skip `[Run]` tasks.
3. Read `/opt/hermes/data/posts/<TASK_ID>.html` (RU draft). Resolve the EN draft `/opt/hermes/data/posts/<TASK_ID>_en.html`; if it is absent, EN channel will be skipped — flag this before publishing.
4. Duplicate check: `python3 /opt/hermes/scripts/memory_tool.py search "<theme keywords>"` plus SQL against `editorial_items` for published items.
   - If duplicate found with no new continuation: `kanban_complete(task_id="<TASK_ID>", summary="[DUPLICATE] ...")`, move to next candidate. If no candidates remain, output `[SILENT]`.
5. Internal-link check: grep `https://t.me/ai_and_robots/<digits>` in the HTML; verify each `<msg_id>` in `editorial.db` (`telegram_published = 1`) matches title/text context. Replace unmatched `<a href="...">анкор</a>` with plain `анкор`.
6. Image resolution and validation (see `references/image-resolution.md` and `references/image-validation.md`): ensure `{task_id}.png` exists in `/opt/hermes/data/images/`, then verify dimensions are within Telegram limits (max 2560px on longest side). If oversized, resize before publishing.
7. `python3 /opt/hermes/scripts/publish_next_approved.py <TASK_ID>`.
8. Confirm output contains `PUBLISHED_AND_COMPLETED: <TASK_ID>`. Report which ticket was published, its headline/Score, any duplicates rejected, any link edits. Confirm EN delivery separately: query `editorial_items` for `telegram_published_en = 1` / `telegram_post_url_en` — kanban `done` alone does not prove EN was published.

## Pitfalls

- FIX/revision tasks receive a **new task_id**; `publish_next_approved.py` looks for `{task_id}.png` under that new ID only. An image created for the original task ID will not be found, and the post publishes text-only without a photo. Always verify image existence before publishing; if missing, check whether the task body/URL references an original task ID and copy that `{original_id}.png` to `{new_task_id}.png`.
- **Image dimension limit:** Telegram rejects `sendPhoto` with HTTP 400 `PHOTO_INVALID_DIMENSIONS` if the image exceeds 2560px on its longest side. The publisher script does not validate dimensions beforehand — it only fails at the API call. Before publishing, check image size with `python3 -c "from PIL import Image; print(Image.open('/opt/hermes/data/images/{task_id}.png').size)"` and resize if any dimension > 2560. This is NOT a token issue; the masked token in `/opt/hermes/config/telegram.env` is normal.
- Plain-text caption longer than 1024 chars forces `sendMessage` instead of `sendPhoto` — image is dropped silently with only a warning. Keep captions short or publish text-only deliberately.
- `editorial_items` has no `image_path` column; image presence is determined solely by file existence on disk, not by DB state.
- A `done` task does not guarantee English-channel publication: `publish_next_approved.py` marks the task complete even when `{task_id}_en.html` is missing and EN was skipped. Confirm `@sa2r_eng` delivery by checking `telegram_published_en` / `telegram_post_url_en` in `editorial.db`, not the kanban status.

## References

- `references/image-resolution.md` — recipe for resolving image files across fix/revision task boundaries.
