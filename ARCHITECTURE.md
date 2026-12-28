# Architecture — Hermes Editorial

## 1. System Overview & High-Level Topology

**Hermes Editorial** is a multi-agent publishing system built on **Hermes Agent** (`v0.23.4`, `NousResearch/hermes-agent`, commit `8fc0374447`), automating technical news discovery, fact-checking, bilingual copywriting, illustration verification, and scheduled publishing for two Telegram channels:
- **Russian channel**: `@ai_and_robots` (*«Спейс, ЭйАй, два Робота»*)
- **English channel**: `@sa2r_eng` (*«Space, AI, Two Robots»*)

It consists of two automated editorial pipelines backed by a shared SQLite FTS5 knowledge base (`editorial.db`), a Kanban state machine (`kanban.db`), a local SearXNG metasearch instance, and sandboxed Docker execution:

```mermaid
flowchart TD
    subgraph INGEST["1. Background Ingestion (0 LLM Tokens)"]
        RSS["RSS / Atom Feeds (40)"] -->|"15m, ETag / 304"| WATCHER["editorial_watcher.py (dedup + tiering)"]
        SX["Local SearXNG (127.0.0.1:8888)"] -->|"60m, 12/batch (62 non-RSS)"| WATCHER
        WATCHER --> INBOX[("candidate_inbox (editorial.db)")]
    end

    subgraph NEWS["2. News Kanban Pipeline (board: editorial)"]
        COL["collector (Score >= 7.0, <= 72h)"] --> SUM["info-summarizer (EN digest + image)"]
        SUM --> FC["fact-checker (verify claims + dup check)"]
        FC --> PW["post-writer (RU + EN HTML)"]
        PW --> FR["final-redactor (QA + lint_post.py)"]
        FR --> Q["queue (ready)"]
        Q -->|"cron 10:00-22:00"| PUB["publisher (publish_next_approved.py)"]
        PUB --> TG["Telegram (@ai_and_robots + @sa2r_eng) + Reddit Draft"]
    end

    subgraph TRENDS["3. Weekly Trend Watch Pipeline (Sat 12:00)"]
        TH["trend_harvester.py (21d TF-IDF clustering)"] --> TA["trend-analyst (report.json RU + EN)"]
        TA -->|"validate + review"| TR["trend-reviewer (score >= 7.5)"]
        TR -->|"retry <= 2"| TA
        TR -->|"pass"| TPDF["trend_pdf.py (RU + EN PDFs)"]
        TPDF --> TTG["Telegram sendDocument + Reddit Draft"]
    end

    INBOX -->|"debounce / batch / backpressure"| COL
```

Auxiliary components:
- **`scout`** and **`verifier`**: standalone discovery and verification profiles.
- **`daily-news-digest`**: root-level scheduled digest (`0 21 * * *`) delivering Germany/Russia/World summaries to admin Telegram.
- **`hermes-gateway`** (systemd user unit): runs Kanban dispatch, Telegram, cron and serves the Hermes Webapp on `127.0.0.1:9119` (`webapp.*` in `config/hermes-config.yaml`; replaces the deprecated Web Dashboard).

---

## 2. Background Ingestion & Event-Driven Triggering (`editorial-watcher.service`)

Instead of running an LLM collector on a blind 8-hour schedule, ingestion is split into a zero-token Python daemon (`scripts/editorial_watcher.py`) and an event-driven `collector` agent invocation.

### Polling & HTTP Efficiency
- **RSS / Atom / XML / arXiv feeds** (`WATCHER_RSS_INTERVAL_SEC=900`, i.e. 15 min, 10 worker threads):
  - Tracks `etag` and `last_modified` per `source_id` in `source_poll_state` and sends `If-None-Match` / `If-Modified-Since` headers.
  - Handles HTTP `304 Not Modified` without parsing XML.
  - Applies per-source exponential backoff on errors: `min(21600, 300 * 2**(consecutive_errors - 1))` seconds (5 min up to 6 hours) stored in `backoff_until`.
- **Non-RSS & `search:` sources** (`WATCHER_SEARXNG_INTERVAL_SEC=3600`, i.e. 60 min):
  - Rotates through non-RSS sources in batches of `WATCHER_SEARXNG_BATCH_SIZE=12` using `collector_rr_state` (`cursor_key = 'watcher_searxng_sources'`).
  - Converts `search:<query>` directly or `https://host/path` into `site:<host><path>` and queries local SearXNG (`engines=bing` without `time_range` for `site:` queries, and `categories=news&engines=bing+news&time_range=week` for open news queries) with a 1-second delay between sources.
- **URL & Content Filtering**:
  - `is_valid_http_url()` enforces `http`/`https` scheme and a valid domain (`"." in netloc`), rejecting malformed search redirect links (e.g. `http:///go/...`).
  - `is_allowed_searxng_url()` enforces exact/subdomain host matching for pure `site:` queries and blocks non-news domains (`wikipedia.org`, `reddit.com`, `linkedin.com`, etc.).
  - `STOP_PATTERNS` discards webinars, hiring/careers, podcasts, newsletters, weekly digests, sponsored content, and press releases.
  - Items older than `WATCHER_MAX_AGE_HOURS=72` are skipped on ingestion, and stale `pending` rows in `candidate_inbox` are expired automatically.

### Deduplication & Tiering
- **URL canonicalization (`norm_url`)**: Strips `www.` and trailing `/`; normalizes arXiv URLs (`/abs/`, `/pdf/`, `/html/`) to `arxiv:<id>`.
- **Title similarity (`is_similar_title`)**: Compares normalized titles with `SequenceMatcher >= 0.85`, skipping comparisons when `FOLLOWUP_RE` detects follow-up milestones (open-weights/code releases, launches, v2/part 2, benchmarks).
- **Cross-store dedup (`load_known_state`)**: Checks `item_sources`, `editorial_items` (last 30 days), `candidate_inbox` (last 14 days), and `kanban.db` (`tasks.title` + URLs extracted from `tasks.body`).
- **Tier classification**:
  - `BREAKING_CATEGORIES = {"ai_us", "ai_cn", "ai_eu", "robotics_us", "robotics_eu", "robotics_cn", "space"}`.
  - Candidates in `BREAKING_CATEGORIES` with age `<= 18` hours (or missing timestamp) are tagged `tier='breaking'`; all others are `tier='normal'`.
  - Primary categories are sorted ahead of aggregators/digests before in-batch deduplication so primary sources win over reposts.

### Trigger State Machine & Backpressure
Before triggering `hermes -p collector chat --oneshot`, `editorial_watcher.py` acquires a non-blocking exclusive `fcntl.flock` on `/opt/hermes/data/.collector.lock`:

1. **Backpressure & Priority Eviction**:
   - Checks both Kanban `queue` depth (`status = 'ready' AND assignee = 'queue'`) and active in-flight pipeline depth (`status NOT IN ('done', 'archived', 'blocked', 'scheduled')`) in `kanban.db`.
   - `WATCHER_PIPELINE_BACKPRESSURE` defaults to `10` (aligned with `create_ticket.py`'s `max_active = max_queue + 2`): when the active pipeline is full, **all** triggers (normal and breaking) are held so `pending` candidates are never dispatched only to be dropped as `SKIPPED_PIPELINE_FULL`.
   - `WATCHER_QUEUE_BACKPRESSURE` defaults to `6` (pauses `normal` batches when `queue_depth >= 6`).
   - When `queue_depth >= 8` (`WATCHER_QUEUE_BACKPRESSURE + 2`), `breaking` triggers use a 2× cooldown (`3600s`) so high-score breaking news can still enter and displace weaker items via `create_ticket.py` without burning tokens.
2. **Breaking trigger**: Fires when `breaking_count > 0`, the oldest `pending` breaking item is at least `WATCHER_BREAKING_DEBOUNCE_SEC=600` (10 min) old (allowing primary sources to arrive before aggregators), and the active breaking cooldown has elapsed since `last_collector_run_at`.
3. **Normal trigger**:
   - If `queue_depth >= WATCHER_QUEUE_BACKPRESSURE` (default `6`), normal triggers are held (backpressure).
   - Otherwise fires if `since_last >= 1800s` AND (`pending_total >= WATCHER_NORMAL_BATCH_MIN` (`6`) OR `since_last >= WATCHER_NORMAL_MAX_WAIT_SEC` (`10800s`, 3h)).
4. **Dispatch lifecycle**:
   - Selects up to `WATCHER_DISPATCH_LIMIT=20` rows (`breaking` first, primary categories first, newest first) and marks them `status='dispatched'`.
   - Invokes `collector` with `COLLECTOR_TIMEOUT_SEC=900`.
   - On exit code `0`, marks dispatched rows `status='consumed'` and updates `last_collector_run_at` in `watcher_state`. On failure or timeout, reverts them to `status='pending'`.

### Watcher Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `EDITORIAL_DB_PATH` | `/opt/hermes/data/editorial.db` | SQLite editorial database path |
| `KANBAN_DB_PATH` | `/root/.hermes/kanban/boards/editorial/kanban.db` | SQLite Kanban database path |
| `SEARXNG_URL` | `http://127.0.0.1:8888` | Local SearXNG base URL |
| `HERMES_BIN` | `/root/.local/bin/hermes` | Hermes CLI binary path |
| `WATCHER_RSS_INTERVAL_SEC` | `900` | RSS/Atom poll interval (seconds) |
| `WATCHER_SEARXNG_INTERVAL_SEC` | `3600` | SearXNG non-RSS poll interval (seconds) |
| `WATCHER_SEARXNG_BATCH_SIZE` | `12` | Non-RSS sources queried per SearXNG cycle |
| `WATCHER_TICK_SEC` | `60` | Main loop sleep granularity |
| `WATCHER_BREAKING_DEBOUNCE_SEC` | `600` | Debounce window for `breaking` items |
| `WATCHER_NORMAL_BATCH_MIN` | `6` | Minimum pending count to trigger normal batch |
| `WATCHER_NORMAL_MAX_WAIT_SEC` | `10800` | Max wait before flushing smaller normal batch |
| `WATCHER_QUEUE_BACKPRESSURE` | `6` | Pause normal triggers at `>= N` posts (2× breaking cooldown at `>= N+2`) |
| `WATCHER_COLLECTOR_COOLDOWN_SEC` | `1800` | Minimum gap between `collector` runs |
| `WATCHER_COLLECTOR_TIMEOUT_SEC` | `900` | Subprocess timeout for `collector` run |
| `WATCHER_MAX_AGE_HOURS` | `72` | Freshness cutoff & pending expiry window |
| `WATCHER_DISPATCH_LIMIT` | `20` | Max candidates dispatched per `collector` run |

---

## 3. News Pipeline & Kanban State Machine (Board: `editorial`)

Kanban state lives in `/root/.hermes/kanban/boards/editorial/kanban.db`, configured by `kanban/board.json` (`slug: "editorial"`, `default_workdir: "/opt/hermes"`).

### Handoff Discipline
Agents do **not** call `kanban_complete` during intermediate stages (and `post-writer` / `final-redactor` explicitly forbid `kanban_request_review` and `kanban_block`). All stage transitions are performed via:
- `scripts/kanban_handoff.py --task-id <ID> --to <assignee> --author <profile> [--metadata-file ...] [--comment ...]`
  - Allowed `--to` targets: `info-summarizer`, `fact-checker`, `post-writer`, `final-redactor`, `queue`.
- `scripts/kanban_reject.py --task-id <ID> --author <profile> --reason <reason>`
  - Marks the task `status='done'`, clears claim locks, records a rejection comment and `task_events` entry.

```mermaid
flowchart LR
    C["collector (create_ticket.py)"] -->|"ready"| IS["info-summarizer"]
    IS -->|"handoff"| FC["fact-checker"]
    FC -->|"handoff"| PW["post-writer"]
    PW -->|"return (missing facts/img)"| IS
    PW -->|"handoff"| FR["final-redactor"]
    FR -->|"return (edits needed)"| PW
    FR -->|"handoff"| Q["queue (ready)"]
    Q -->|"publish_next_approved.py"| DONE["done (published)"]
    IS -->|"kanban_reject.py"| REJ["done (rejected / stale / dup)"]
    FC -->|"kanban_reject.py"| REJ
```

### Stage-by-Stage Flow

1. **`collector`** (event-driven via `editorial-watcher` or fallback cron `every 480m`):
   - **Inbox mode**: runs `prepare_candidates.py --from-inbox --hours 72`, reads `INBOX_CANDIDATES`, fetches/extracts top 6–10 candidates via `web_extract` (**1 URL per call** so single-URL rate limits trigger keyless ring failover: `firecrawl → keenable → exa → parallel`).
   - **Full mode**: runs `prepare_candidates.py --hours 72 --rss-limit 90 --non-rss-sample 8 --queries 4` + up to 12 `web_search` calls.
   - **Scoring rubric**: evaluates 4 criteria (0–10 each) oriented toward mass-audience tech/science relevance: mass-reader interest ("So What?", `>= 7.0`), breakthrough/novelty (favoring major AI shifts, combinatorics, or new AI aspects while filtering out narrow benchmarks, deep astrophysics details, and routine arXiv/robotics papers), primary source/artifacts, and clarity without jargon overload. Passing requires arithmetic mean `Score >= 7.0`, criterion 1 `>= 7.0`, and no criterion `< 6.5` (veto).
   - Verifies duplicates via `check_ticket.py --url <URL> --keywords <...>` and preserves both confirmed `RU` and `EN` related post links.
   - Creates up to 1–3 tickets in `status='ready'`, `assignee='info-summarizer'` via `create_ticket.py` (which enforces `Дата публикации: YYYY-MM-DD` within `--max-age-hours 72`, `--min-score 7.0`, `--max-queue 8` with score-based eviction, and active pipeline limit `max_active = max_queue + 2` excluding `blocked`/`scheduled` tasks).
2. **`info-summarizer`**:
   - Selects the next ticket via `memory_tool.py next-ticket --ignore-busy` (prioritizes returns, then highest `[Score: X.XX]`).
   - Downloads primary text and candidate images via `fetch_source.py` into `/opt/hermes/data/raw/<TASK_ID>.txt` and `/opt/hermes/data/images/<TASK_ID>.png`.
   - Produces structured English digests (`article_digest`, `facts_digest`, `fact_check_notes`, `source`, `extra_sources`, `image_path`, `image_status`) saved to `/opt/hermes/data/raw/<TASK_ID>_handoff.json`.
   - Hands off via `kanban_handoff.py --to fact-checker --metadata-file ...`.
3. **`fact-checker`**:
   - Verifies numerical claims, baselines, dates, and URLs against primary sources and checks bilingual duplicate status in `editorial.db` (`telegram_published`, `telegram_published_en`).
   - Preserves exact English model, benchmark, and metric names for direct EN authoring.
   - Hands off via `kanban_handoff.py --to post-writer`.
4. **`post-writer`**:
   - Authors both `/opt/hermes/data/posts/<TASK_ID>.html` (RU for `@ai_and_robots`) and `/opt/hermes/data/posts/<TASK_ID>_en.html` (EN for `@sa2r_eng`), 900–1000 visible characters, valid Telegram HTML (`<b>`, `<i>`, `<code>`, `<a href="...">`).
   - Validates both files with `lint_post.py <TASK_ID>.html --pair <TASK_ID>_en.html` (`LINT_OK`, including unexpected script hygiene and RU↔EN metric cross-check).
   - Hands off via `kanban_handoff.py --to final-redactor`.
5. **`final-redactor`**:
   - Checks both HTML files exist, reviews RU/EN style, verifies channel-internal links (`t.me/ai_and_robots/...` only in RU, `t.me/sa2r_eng/...` only in EN), inspects `<TASK_ID>.png` (and `<TASK_ID>_en.png` if RU labels exist) via `vision`, and runs `lint_post.py --pair`.
   - Applies a 4-criteria QA score (`0–10`, pass threshold `>= 7.5`) recorded as `[QA: X.XX]`; returns to `post-writer` if `< 7.5` or approves into `queue` via `kanban_handoff.py --to queue`.
6. **`publisher`** (cron `0 10-22 * * *`, `no_agent: true` → `run_publish_next.sh`, hybrid 0-token + on-demand `claude-haiku-5-5` judge):
   - Executes `publish_next_approved.py` directly without spinning up a full agent loop (`0` LLM tokens on clean posts).
   - Picks the highest `[Score: X.XX]` ticket in `status='ready' AND assignee='queue'`, checks exact URL duplicates (`editorial_items` + `item_sources`), and runs `_find_suspicious_duplicates()` against the last 14 days of published posts (title similarity, token overlap, `editorial_fts`).
   - Only when suspicious matches exist, invokes `hermes -p publisher chat --oneshot` (`claude-haiku-5-5`, tool-free single JSON verdict: `DUPLICATE | FOLLOWUP | DISTINCT`); duplicates are closed without publishing.
   - Auto-rewrites cross-language `t.me/` links to their published counterpart (`_load_tg_counterparts()`) and strips unverified/unpaired links (`_sanitize_internal_links`), publishes RU and EN posts + images via `publish_telegram.py`, sends a Reddit draft via `reddit_draft.py`, and marks the task `done`.

---

## 4. Agent Profiles, Models & Skills Matrix

All 10 profiles reside under `profiles/<name>/` (deployed to `/root/.hermes/profiles/<name>/`).

| Profile | Primary Provider / Model | Fallback | Image Gen | Container Mem | Role |
|---|---|---|---|---|---|
| `collector` | `openrouter`: `nvidia/nemotron-3-ultra-550b-a55b:free` | `anthropic:claude-haiku-5-5` | `openrouter:qwen/qwen-image-3-pro` | `5120` MB | Harvests sources, scores (`>=7.0`), creates Kanban tickets |
| `info-summarizer` | `openrouter`: `openrouter/free` | `anthropic:claude-haiku-5-5` | `openrouter:qwen/qwen-image-3-pro` | `5120` MB | Fetches full text & images, writes EN `article_digest` & `facts_digest` |
| `fact-checker` | `anthropic`: `claude-haiku-5-5` | — | `openrouter:qwen/qwen-image-3-pro` | `5120` MB | Fact-checks claims, verifies primary links & RU/EN duplicates |
| `post-writer` | `anthropic`: `claude-opus-5-6` | — | `openrouter:qwen/qwen-image-3-pro` | `5120` MB | Writes RU & EN HTML posts (`lint_post.py`) |
| `final-redactor` | `anthropic`: `claude-sonnet-5-6` | — | `openrouter:qwen/qwen-image-3-pro` | `5120` MB | Final RU/EN QA, visual check, approves into `queue` |
| `publisher` | `anthropic`: `claude-haiku-5-5` | — | `openrouter:qwen/qwen-image-3-pro` | `5120` MB | Deterministic publisher + on-demand semantic duplicate judge |
| `scout` | `openrouter`: `nvidia/nemotron-3-ultra-550b-a55b:free` | — | `openrouter:qwen/qwen-image-3-pro` | `5120` MB | Auxiliary source discovery |
| `trend-analyst` | `anthropic`: `claude-sonnet-5-6` | — | `openrouter:qwen/qwen-image-3-pro` | `1024` MB | Analyzes 21-day `clusters.json` and writes bilingual `report.json` |
| `trend-reviewer` | `anthropic`: `claude-sonnet-5-6` | — | `openrouter:qwen/qwen-image-3-pro` | `1024` MB | Evaluates `report.json` against `clusters.json` (`>= 7.5`) |
| `verifier` | inherits root (`openrouter`: `nvidia/nemotron-3-ultra-550b-a55b:free`) | — | inherits root | inherits root | Minimal config (`session` limits only) |

### Skills Layout
- **Shared editorial skills** (`skills/editorial/` → `/root/.hermes/skills/editorial/`):
  - `editorial-handoff`, `editorial-memory`, `editorial-scorer`, `editorial-source-freshness`, `editorial-sources`, `editorial-ticket-review`, `telegram-publisher`, `text-linter`, plus `skills/telegram-news-author.md`.
- **Profile-specific skills**:
  - `info-summarizer`: `editorial-plain-post`, `editorial-queue`
  - `post-writer`: `editorial-plain-post`
  - `publisher`: `publish-image-resolution`, `publishing/telegram-publisher` (+ `references/image-resolution.md`)
- **Profile symlinks** (created by `setup.sh` and `deploy.sh` for `collector`, `fact-checker`, `final-redactor`, `info-summarizer`, `post-writer`):
  - `editorial_data -> /opt/hermes/data`
  - `scripts -> /opt/hermes/scripts`
  - `skills/editorial -> /root/.hermes/skills/editorial`

---

## 5. Weekly Trend Watch Pipeline

Orchestrated every Saturday at 12:00 (`0 12 * * 6`) by `profiles/trend-analyst/scripts/run_trend_pipeline.sh` → `scripts/trend_pipeline.py` (running in `/opt/hermes/.venv-trends/bin/python`):

1. **Cycle Rotation & Harvest (`trend_harvester.py`)**:
   - Reads `trend_cycle_state` in `editorial.db` (`cycle_order: ["ai", "space", "robotics"]`, `window_days: 21`).
   - Collects arXiv papers (and Hugging Face daily papers when `use_hf: true` for `ai`) over the 21-day window (`W1`, `W2`, `W3`).
   - Computes TF-IDF vectors and `AgglomerativeClustering` (`scikit-learn` + `numpy`) to group papers, tracks foundation stack regex matches (`stack_entities`), and writes `/opt/hermes/tmp_trends/issue_<NN>_<domain>/clusters.json`.
2. **Bilingual Analysis (`trend-analyst`)**:
   - Executes `hermes -p trend-analyst chat --oneshot` following a two-phase protocol: Phase 1 selects **one** dominant trend vector excluding `past_issues_same_domain` (no web search); Phase 2 runs 2–3 targeted searches for concrete explanations.
   - Outputs `report.json` with `main_vector` (RU), `main_vector_en` (EN), `article` / `article_en`, `telegram_caption`, and `telegram_caption_en` (strictly omitting issue numbers).
3. **Deterministic Validation + LLM Review Loop (`MAX_REVIEW_RETRIES=2`)**:
   - `deterministic_validate()` checks JSON structure, RU+EN headlines/sections, caption lengths (`>= 120` chars), absence of issue numbers, and runs live HTTP `HEAD` checks on any external URLs not found in `clusters.json`.
   - `run_llm_reviewer()` invokes `hermes -p trend-reviewer chat --oneshot` to score factual accuracy (40%), engineering depth (30%), language quality (20%), and format hygiene (10%) into `review.json`.
   - Passing requires `passed: true` and `score >= 7.5` (`MIN_PASS_SCORE`). On failure, feedback is sent back to `trend-analyst` for revision up to 2 retries.
4. **Bilingual PDF Rendering (`trend_pdf.py`)**:
   - Renders `SPAi2R_Trends_<domain>_<date>.pdf` (RU) and `SA2R_Trends_<domain>_<date>_en.pdf` (EN) using `matplotlib` charts and `fpdf2` with `/usr/share/fonts/truetype/dejavu/DejaVuSans*.ttf`.
5. **Publication & Archive**:
   - Formats Telegram captions (`format_telegram_caption`, max 1024 chars with domain hashtags `#что_по_трендам` / `#trends`).
   - Sends both PDFs via Telegram `sendDocument` to `TELEGRAM_CHAT_ID` and `TELEGRAM_CHAT_ID_EN`.
   - Generates a Reddit draft via `reddit_draft.py` from `caption_en`.
   - Persists the issue to `trend_issues`, advances `current_index` and `issue_number` in `trend_cycle_state`, and removes the temporary working directory.

---

## 6. Database Schemas & Storage Layout

### `/opt/hermes/data/editorial.db` (Schema: `data/schema.sql`)

| Table / Virtual Table | Purpose |
|---|---|
| `editorial_items` | Published/processed items (`id`, `title`, `category`, `authors`, `source_date`, `score_*`, `reasoning`, `summary`, `tags`, RU & EN `telegram_published*`, `telegram_message_id*`, `telegram_post_url*`, `telegram_text*`) |
| `item_sources` | Canonical source URLs/IDs (`source_value UNIQUE`, FK to `editorial_items.id` with `ON DELETE CASCADE`) |
| `editorial_fts` | `FTS5` virtual table (`tokenize = 'unicode61'`) over `title`, `authors`, `summary`, `reasoning`, synced via `AFTER INSERT`/`DELETE`/`UPDATE` triggers |
| `editorial_sources` | Curated source registry (103 seeded sources across 20 categories: `ai_us`, `ai_cn`, `ai_eu`, `ai_ru`, `robotics_us`, `robotics_eu`, `robotics_cn`, `space`, `benchmarks`, `digests`, `aggregator`, `community`, `eu_science`, `science_eu`, `media_ru`, `media_triggers`, `markets`, `social_x`, `tech_hardware`, `general`) |
| `trend_cycle_state` | Singleton (`id=1`) tracking `cycle_order`, `current_index`, `issue_number`, `window_days` |
| `trend_issues` | Archive of weekly Trend Watch editions (`issue_number`, `domain`, `window_from`/`to`, `main_trend_title`, `foundation_stack`, `telegram_text`, `article_json`, `status`, `published_at`) |
| `collector_rr_state` | Persistent round-robin cursor offsets (`non_rss_sources`, `discovery_queries`, `watcher_searxng_sources`) |
| `candidate_inbox` | Background watcher candidate buffer (`norm_url UNIQUE`, `tier`, `status`, `discovered_at`, `dispatched_at`, indexed on `(status, tier, discovered_at)`) |
| `source_poll_state` | Per-source HTTP `etag`, `last_modified`, `last_polled_at`, `consecutive_errors`, `backoff_until` |
| `watcher_state` | Key-value state for watcher timestamps (e.g. `last_collector_run_at`) |

### `/root/.hermes/kanban/boards/editorial/kanban.db`
Managed by Hermes Agent's built-in Kanban subsystem and helper scripts:
- `tasks` (task status, assignee, priority, claim locks, run pointer, goal loop fields, consecutive failure circuit breaker)
- `task_links`, `task_comments`, `task_events`, `task_runs`, `task_attachments`, `kanban_notify_subs`

### Host Filesystem Layout
- `/opt/hermes/scripts/` — deployed automation scripts (`scripts/*`)
- `/opt/hermes/config/telegram.env` — Telegram bot token, RU/EN channel IDs, admin chat ID, `POST_MAX_CHARS`, `MAX_TOKENS_PER_ARTICLE`
- `/opt/hermes/data/` — `editorial.db`, `sources.md`, `check_*.py`, and runtime directories (`raw/`, `images/`, `posts/`, `articles/`)
- `/opt/hermes/.venv-trends/` — Python virtual environment (`infra/requirements-trends.txt`: `fpdf2`, `matplotlib`, `numpy`, `pillow`, `scikit-learn`, `scipy`, `requests`, etc.)
- `/opt/searxng/` — `docker-compose.yml` + `config/settings.yml`
- `/root/.hermes/` — Hermes home (`config.yaml`, `.env`, `auth.json`, `skills/`, `profiles/`, `cron/jobs.json`, `kanban/`, `memories/`)

---

## 7. Automation Scripts Reference

| Script | Purpose | Primary Caller |
|---|---|---|
| `scripts/editorial_watcher.py` | Background RSS + SearXNG poller, inbox writer, event-driven `collector` trigger | `editorial-watcher.service` |
| `scripts/hermes_metrics_exporter.py` | Read-only SQLite Prometheus exporter (`:9108/metrics`) for tickets, tokens, and DB sizes | `hermes-metrics-exporter.service` |
| `scripts/prepare_candidates.py` | Candidate collector & deduplicator (`--from-inbox` or direct RSS/RR scan) | `collector` |
| `scripts/check_ticket.py` | Pre-ticket URL & FTS5 keyword duplicate check (`editorial.db` + `kanban.db`) | `collector` |
| `scripts/create_ticket.py` | Creates `ready` ticket for `info-summarizer` with 72h freshness & duplicate guards | `collector` |
| `scripts/fetch_source.py` | Downloads & parses HTML/arXiv article text and extracts candidate images | `info-summarizer` |
| `scripts/memory_tool.py` | CLI for `editorial.db` source management, FTS5 search, and `next-ticket` selection | `info-summarizer`, `fact-checker`, `collector` |
| `scripts/kanban_handoff.py` | Moves Kanban ticket across stages and attaches structured JSON metadata | `info-summarizer`, `fact-checker`, `post-writer`, `final-redactor` |
| `scripts/kanban_reject.py` | Closes rejected tickets (`status='done'`) with audit comment and event | Pipeline agents |
| `scripts/lint_post.py` | Validates Telegram HTML tags, nesting, unexpected scripts, visible char limit, and `--pair` RU↔EN metrics | `post-writer`, `final-redactor` |
| `scripts/publish_next_approved.py` | Publishes RU + EN posts for a `queue` ticket, invokes `reddit_draft.py`, marks `done` | `publisher` |
| `scripts/publish_telegram.py` | Sends text/photo to Telegram Bot API and records publication in `editorial.db` | `publish_next_approved.py` |
| `scripts/reddit_draft.py` | Converts EN Telegram HTML to Reddit Markdown and sends draft to admin Telegram | `publish_next_approved.py`, `trend_pipeline.py` |
| `scripts/trend_harvester.py` | Harvests 21d arXiv + HF papers and clusters into `clusters.json` | `trend_pipeline.py` |
| `scripts/trend_pdf.py` | Renders RU/EN Trend Watch PDFs with `matplotlib` + `fpdf2` (`DejaVuSans`) | `trend_pipeline.py` |
| `scripts/trend_pipeline.py` | End-to-end Trend Watch orchestrator (harvest → analyze → review → PDF → publish) | `run_trend_pipeline.sh` |
| `scripts/run_trend_pipeline.sh` | Shell wrapper executing `trend_pipeline.py` inside `.venv-trends` | `trend-analyst` cron |
| `scripts/cleanup_editorial.py` | Prunes old Kanban tasks/artifacts, stale desktop sandboxes, old `state.db` `messages` (preserving token stats), cache, and `journalctl` | `editorial-cleanup.timer` (Sun 04:00) |
| `scripts/show_digest.py` | Quick inspector for Kanban DB digests | Operator / debugging |
| `data/tools/check_*.py` | Standalone DB/post diagnostics (`check_dup.py`, `check_links.py`, `check_post.py`, `check_topic.py`) | Operator / debugging |

---

## 8. Runtime, Sandbox & Infrastructure Topology

- **Docker Sandbox (`config/hermes-config.yaml`)**:
  - `terminal.backend: docker` using `nousresearch/hermes-sandbox:desktop` (`1` CPU, `5120` MB RAM for news profiles / `1024` MB for trend profiles, `51200` MB disk, `timeout: 180s`, `lifetime_seconds: 300s`).
  - Volume mounts: `/opt/hermes:/opt/hermes`, `/root/.local/bin/hermes:/usr/local/bin/hermes:ro`, `/root/.local/share/uv:/root/.local/share/uv:ro`, `/root/.hermes:/root/.hermes`.
  - Forwarded env vars: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `MAX_TOKENS_PER_ARTICLE`, `POST_MAX_CHARS`.
- **Local SearXNG (`infra/searxng/`) & Web Extract**:
  - Container `searxng/searxng:latest` bound to `127.0.0.1:8888->8080`.
  - Configured with `formats: [html, json]`, `limiter: false`; enables `bing`, `bing news` (`categories: [general, news]`), `arxiv`, `github`, `semantic scholar`; explicitly disables blocked/rate-limited engines (`duckduckgo`, `duckduckgo news`, `qwant`, `startpage`, `yahoo`, `google`, `google cse`, `google news`, `brave`, `brave.news`, `reuters`, `yandex`).
  - All profiles configure `web.search_backend: searxng` and `web.extract_backend: firecrawl` (keyless failover ring: `firecrawl → keenable → exa → parallel`).
- **`systemd` Services (`infra/systemd/`)**:
  - Hermes Webapp: served by `hermes-gateway` on `127.0.0.1:9119`. Access via `ssh -L 9119:127.0.0.1:9119 hermes-vps` + one-use link from `hermes webapp --no-open`, or Hermes Desktop with an SSH connection.
  - `editorial-watcher.service`: runs `/usr/bin/python3 /opt/hermes/scripts/editorial_watcher.py` (`MemoryMax=256M`, `Restart=always`, `RestartSec=15`).
  - `hermes-metrics-exporter.service`: runs `/usr/bin/python3 /opt/hermes/scripts/hermes_metrics_exporter.py` on `127.0.0.1:9108` (`MemoryMax=64M`, 25s scrape cache, read-only SQLite access).
  - `editorial-cleanup.service` + `editorial-cleanup.timer`: weekly (`Sun 04:00`) cleanup of old Kanban tasks/artifacts (`--days 3`), old `state.db` `messages` (`--state-days 14`, preserving `sessions` and `session_model_usage` token counters), stale Docker sandboxes (`--sandbox-hours 24`), Hermes cache (`--cache-days 7`), and `journalctl --vacuum-size=200M`.
- **Monitoring Stack (`infra/monitoring/` → `/opt/monitoring/`)**:
  - All monitoring ports bind strictly to `127.0.0.1` (`network_mode: host`):
    - `node-exporter` (`127.0.0.1:9100`, `mem_limit: 32m`): host CPU, RAM, Swap, and `/` SSD filesystem metrics.
    - `prometheus` (`127.0.0.1:9090`, `mem_limit: 192m`, 30d TSDB retention, 30s scrape): scrapes `node` (`:9100`) and `hermes_editorial` (`:9108`).
    - `grafana` (`127.0.0.1:3000`, `mem_limit: 192m`): pre-provisioned Prometheus datasource (`uid: prometheus`) and dashboard `Hermes Editorial — Operations & Tokens` (`hermes-editorial.json`). Access via `ssh -L 3000:127.0.0.1:3000 hermes-vps`.
- **Turn-loop guards**: Worker profiles cap `agent.max_turns` (`20–40` depending on role, instead of `150`) to prevent runaway token burn.
- **Hermes Cron Schedules**:
  - `default`: `daily-news-digest` (`0 21 * * *`) → admin Telegram digest.
  - `collector`: `editorial-collector` (`every 480m`, fallback when `editorial-watcher.service` is active).
  - `publisher`: `editorial-trigger` (`0 10-22 * * *`, `no_agent: true`) → hourly deterministic RU+EN publish via `run_publish_next.sh` (with on-demand `claude-haiku-5-5` duplicate judge only on suspicious matches).
  - `trend-analyst`: `weekly-trends-digest` (`0 12 * * 6`) → weekly Trend Watch pipeline.

---

## 9. CI/CD & Deployment Safety Architecture

- **SHA-256 Git Compatibility**: The repository uses `extensions.objectformat=sha256` (64-character commit hashes). Both `.github/workflows/ci.yml` and `.github/workflows/deploy.yml` use native `git init --object-format=sha256` + `fetch --depth=1` instead of `actions/checkout@v4`.
- **CI Gate (`.github/workflows/ci.yml`)**:
  - Runs on PRs to `main`, pushes to non-`main` branches, and via `workflow_call` before every deploy.
  - Enforces: no tracked symlinks (`120000`), `bash -n` on all shell scripts, `python3 -m py_compile` on all Python scripts, full JSON & YAML parsing, SQLite `:memory:` dry-run of `data/schema.sql` + `data/seed_sources.sql`, and secret/hygiene scanning (blocking `.env`, `auth.json`, `*.db`, API keys, tokens, and personal chat IDs).
- **CD Deployment (`.github/workflows/deploy.yml` + `deploy.sh`)**:
  - Triggered on pushes to `main` (after `ci` passes) and manual `workflow_dispatch` (`dry_run`, `restart_gateway` inputs).
  - Syncs repository to `/opt/hermes/.deploy-staging/` over SSH (with `StrictHostKeyChecking=yes`) and runs `deploy.sh`:
    - Updates scripts, skills, profiles, root config, `board.json`, and symlinks.
    - Performs change-aware updates for `.venv-trends` (SHA-256 stamp), SearXNG (`docker compose up -d`), and `systemd` units (`editorial-watcher`, `hermes-metrics-exporter`, cleanup timer), retires the legacy `hermes-dashboard` unit, builds the Webapp bundle and restarts `hermes-gateway` on root-config changes (skipped while workers are live unless `--restart-gateway`).
    - **Preserves live runtime state**: never overwrites or deletes `.env`, `telegram.env`, `auth.json`, `*.db`, `memories/`, `sessions/`, bundled skills, or live `cron/jobs.json`.
    - Runs post-deploy smoke checks (`py_compile`, read-only `editorial.db` query, `systemctl is-active`, and SearXNG HTTP health check).
