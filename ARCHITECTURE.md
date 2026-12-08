# Architecture — Hermes Editorial

## Overview

Hermes Editorial is a multi-agent publishing system built on **Hermes Agent** (`v0.23.4`, `NousResearch/hermes-agent`), combining:
1. A **Kanban-driven News Pipeline** (6 sequential agent stages) that turns raw RSS/arXiv/web releases into fact-checked, bilingual (RU + EN) Telegram posts.
2. A **Weekly Trend Watch Pipeline** that clusters 21 days of domain items (`ai`, `space`, `robotics`), drafts a bilingual deep-dive report, reviews it for factual accuracy, renders RU/EN PDFs, publishes to Telegram, and generates a Reddit draft.
3. A **Local Infrastructure Layer** consisting of SQLite FTS5 (`editorial.db`), SearXNG (`127.0.0.1:8888`), Docker sandboxed execution (`nousresearch/hermes-sandbox:desktop`), and `hermes-dashboard.service`.

## 1. News Pipeline (Kanban Board: `editorial`)

```
[editorial-watcher] ──(event)──▶ [collector] ──▶ [info-summarizer] ──▶ [fact-checker] ──▶ [post-writer] ──▶ [final-redactor] ──▶ [publisher]
 (15m RSS / 60m SearXNG)          (inbox)            (ready)            (dossier)          (RU+EN HTML)         (QA/lint)        (cron 10-22h)
```

- **Background Watcher (`editorial-watcher.service`)**: Runs `scripts/editorial_watcher.py` continuously (0 LLM tokens), polling RSS/Atom (`ETag`/`If-Modified-Since` + error backoff) and non-RSS/search sources via local SearXNG (`127.0.0.1:8888`). Deduplicated items land in `candidate_inbox` (`tier`: `breaking` vs `normal`), and `collector` is triggered via `hermes -p collector chat --oneshot` with a 10-minute debounce for breaking items, batching/max-wait for normal items, and Kanban `queue` backpressure (`>= 6` ready items).
- **Kanban state**: Managed in `/root/.hermes/kanban/boards/editorial/kanban.db` with `board.json` (`default_workdir: /opt/hermes`).
- **Handoff mechanism**: Agents do **not** call `kanban_complete` prematurely; transitions between stages use `/opt/hermes/scripts/kanban_handoff.py` (which updates assignee/status and records structured handoff comments) or `/opt/hermes/scripts/kanban_reject.py` for rejections.
- **Profiles & Roles**:
  - `collector`: Runs `prepare_candidates.py --from-inbox` (or full poll in fallback/manual runs), deduplicating against `editorial.db` and `kanban.db` with a 72-hour freshness window, and creates tickets via `create_ticket.py`.
  - `info-summarizer`: Fetches full source text/images (`fetch_source.py`) and summarizes technical essence.
  - `fact-checker`: Verifies claims against primary sources, checks bilingual duplicates (`editorial.db` `telegram_published` & `telegram_published_en`), and preserves exact English model/benchmark names.
  - `post-writer`: Produces `<TASK_ID>.html` (RU for `@ai_and_robots`) and `<TASK_ID>_en.html` (EN for `@sa2r_eng`), validated by `lint_post.py`.
  - `final-redactor`: Performs final editorial review and approves for publishing.
  - `publisher`: Triggered hourly (`10:00–22:00`) via `publish_next_approved.py` → `publish_telegram.py`, updating `editorial.db` and generating optional Reddit drafts (`reddit_draft.py`).
  - `scout` & `verifier`: Auxiliary source discovery and verification profiles.

## 2. Weekly Trend Watch Pipeline

Orchestrated by `/opt/hermes/scripts/run_trend_pipeline.sh` → `trend_pipeline.py` (using `/opt/hermes/.venv-trends/bin/python`):
1. **Cycle State**: `trend_cycle_state` in `editorial.db` rotates `["ai", "space", "robotics"]` with a 21-day window (`W1`, `W2`, `W3`).
2. **Harvest & Cluster**: `trend_harvester.py` pulls and clusters domain items using `numpy` + `scikit-learn` into `clusters.json`.
3. **Analyze & Review**: `trend-analyst` selects the single strongest trend and produces bilingual `report.json`; `trend-reviewer` scores it against `clusters.json` (threshold `>= 7.5`).
4. **Render & Publish**: `trend_pdf.py` renders RU/EN PDF reports with `matplotlib` charts and `fpdf2` (using `/usr/share/fonts/truetype/dejavu/DejaVuSans*.ttf`), then publishes to Telegram and creates a Reddit draft.

## 3. Database Schema (`/opt/hermes/data/editorial.db`)

- `editorial_items`: Published/processed items with scores (`score_total`, `score_tech`, `score_res`, `score_source`), RU & EN Telegram metadata (`telegram_published`, `telegram_published_en`, message IDs, URLs, HTML text).
- `editorial_fts`: SQLite `FTS5` (`unicode61`) virtual table synced via triggers for fast duplicate & topic search (`memory_tool.py`).
- `item_sources`: Canonical URLs/IDs (`UNIQUE`) for strict deduplication.
- `editorial_sources`: Curated source registry (80+ sources across `ai_us`, `ai_cn`, `ai_eu`, `ai_ru`, `robotics_us`, `robotics_eu`, `robotics_cn`, `space`, `benchmarks`, `digests`, `aggregator`, etc.).
- `trend_cycle_state` & `trend_issues`: Weekly Trend Watch rotation state and issue archive.
- `collector_rr_state`: Round-robin cursor offsets for source harvesting.
- `candidate_inbox`, `source_poll_state`, `watcher_state`: Event-driven background watcher inbox, HTTP `ETag`/`Last-Modified` + error backoff state, and trigger timestamps.

## 4. Runtime & Sandbox Topology

- **Terminal Backend**: `docker` (`nousresearch/hermes-sandbox:desktop`), mounting `/opt/hermes`, `/root/.hermes`, `/root/.local/bin/hermes`, and `/root/.local/share/uv`.
- **Web Search**: Local SearXNG container (`infra/searxng/`) bound to `127.0.0.1:8888` with `json` format enabled (`brave`, `arxiv`, `github`, `semantic scholar`).
- **Models**: Configured per profile in `profiles/<name>/config.yaml` (primarily OpenRouter `nvidia/nemotron-3-ultra-550b-a55b:free` with `openai-codex` fallbacks, plus `qwen/qwen-image-3-pro` / `gpt-image-2` for image generation).
- **Systemd**: `hermes-dashboard.service` runs `/root/.local/bin/hermes dashboard` and `editorial-watcher.service` runs `/usr/bin/python3 /opt/hermes/scripts/editorial_watcher.py` on boot.
