---
name: editorial-queue
description: Use when processing Kanban queues. Continue after closures.
version: 1.0.0
author: OpenAI
license: MIT
metadata:
  hermes:
    tags: [editorial, kanban, queue, workflow]
    related_skills: [editorial-handoff, editorial-memory]
---

# Editorial Queue Processing

## When to Use
Use when an editorial task defines queue-selection rules or a continue-after-rejection requirement.

1. Read the current task's full state and board queue; follow the task's assignment, status, and priority rules.
2. Treat each ticket closure as a ticket-level event, not the end of the session. After closing a rejected stale/duplicate ticket, immediately rerun the prescribed deterministic selector, claim the returned next ticket, and repeat the full validation workflow; do not wait for another user prompt or merely report that you will continue. If claiming fails because another worker holds the ticket lock, leave it to that worker and immediately select the next eligible ticket; do not treat the lock race as a rejection.
3. Track only rejections made during the current session when applying a consecutive-rejection limit. Apply the limit stated in the governing workflow unless the user explicitly steers the session to continue; a later explicit request to keep going supersedes an earlier user-set session stop threshold. Stop only when an explicit terminal condition is actually reached: a supplied specific task ID restricts work to that ticket, the selector reports no eligible ticket, the currently applicable rejection limit is reached, or one valid ticket has been sent to review. Before stopping on a limit, close the final rejected ticket and verify the count.
4. Separate ticket-level handoff from queue-level completion. Ending the current run after `kanban_request_review` applies to that ticket's review handoff; it does not cancel a separate instruction to continue after closing a rejected ticket.
5. Before explaining why work stopped or a ticket was completed, inspect its history/comments. `done` is a status, not a completion reason; verify whether the event trail shows rejection, review handoff, or another outcome.

**Pitfall:** Never infer review completion or queue exhaustion from `done` alone; status names omit the reason, so inspect ticket history to avoid false explanations and skipped work.