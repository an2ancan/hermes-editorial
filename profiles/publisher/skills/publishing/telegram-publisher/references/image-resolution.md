# Image Resolution — Fix Task Pitfall

## Rule

`publish_next_approved.py` resolves images as `/opt/hermes/data/images/{task_id}.png` where `task_id` is the **kanban task being published**, not any ID referenced inside the task body.

## Failure mode

When a fix task (e.g. `t_26c0f7dc`) is created to correct an original task (e.g. `t_87edbf77`), the image file `t_87edbf77.png` exists but `t_26c0f7dc.png` does not. The publisher appends no image flag, so `publish_telegram.py` calls `sendMessage` without a photo.

## Recipe

Before publishing a fix task:

1. `ls /opt/hermes/data/images/{task_id}.png` — check existence first.
2. If missing, scan the task body/HTML for the original task ID (URL match, `t_<hex>` pattern, or explicit `image_path` mention).
3. `cp /opt/hermes/data/images/{original_id}.png /opt/hermes/data/images/{task_id}.png`.
4. Verify `ls -la /opt/hermes/data/images/{task_id}.png` succeeds, then publish.

## Verification

After publishing, confirm the output shows `SUCCESS (sendPhoto)` — not `SUCCESS (sendMessage)` — when an image was intended.

---

*Do not convert incident names into file names. This reference covers the general class: fix-task image inheritance.*