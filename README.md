# Hermes Editorial (`@ai_and_robots` / `@sa2r_eng`)

Reproducible multi-agent editorial pipeline built on [Hermes Agent](https://github.com/NousResearch/hermes-agent) (`v0.23.4`, commit `8fc0374447`).
It automates source harvesting, freshness & duplicate filtering, fact-checking, bilingual (RU + EN) Telegram post authoring, redaction, scheduled publishing, and weekly **Trend Watch** PDF digests + Reddit drafts.

![Hermes Editorial Architecture](assets/architecture-linkedin.png)

## Repository Layout

- `profiles/` — 10 specialized Hermes agent profiles (`SOUL.md`, `config.yaml`, `profile.yaml`, `cron/jobs.json`, and profile-specific skills):
  - **News pipeline**: `collector` → `info-summarizer` → `fact-checker` → `post-writer` → `final-redactor` → `publisher`
  - **Weekly Trend Watch**: `trend-analyst`, `trend-reviewer`
  - **Support**: `scout`, `verifier`
- `skills/` — Shared editorial skills (`editorial/*` and `telegram-news-author.md`).
- `scripts/` — Python & Bash automation scripts deployed to `/opt/hermes/scripts/` (background `editorial_watcher.py`, Prometheus `hermes_metrics_exporter.py`, candidate prep, Kanban handoff/reject, post linter, FTS5 memory tool, Telegram publisher, Reddit draft generator, and Trend Watch pipeline).
- `data/` — SQLite schema (`schema.sql`), curated source seed (`seed_sources.sql`, `sources.md`), and DB check utilities (`data/tools/`).
- `config/` — Sanitized root Hermes config (`hermes-config.yaml`) and `telegram.env.example`.
- `cron/` — Root scheduled jobs (`daily-news-digest`).
- `kanban/` — Editorial Kanban board definition (`board.json`).
- `infra/` — Local SearXNG (`docker-compose.yml` + `settings.yml`), monitoring stack (`infra/monitoring/` with Prometheus, Grafana, `node_exporter`, and provisioned dashboards), `systemd` units (`hermes-dashboard.service`, `editorial-watcher.service`, `hermes-metrics-exporter.service`, `editorial-cleanup.service`/`.timer`), and pinned Python requirements (`requirements-trends.txt`) for `/opt/hermes/.venv-trends`.
- `setup.sh` — Idempotent bootstrap script for Ubuntu hosts.
- `deploy.sh` — Safe, idempotent VPS deployment script (`--dry-run`, `--restart-gateway`) used by CD.

## Prerequisites

- Ubuntu 24.04+ / 26.04 LTS (or compatible Linux)
- [Hermes Agent](https://github.com/NousResearch/hermes-agent) installed at `~/.hermes/hermes-agent` (`hermes` CLI in `~/.local/bin/hermes`)
- Docker + Docker Compose (for `nousresearch/hermes-sandbox:desktop` and local SearXNG)
- Python 3.12+ (tested on Python 3.14) and `sqlite3`
- `fonts-dejavu-core` (required by `trend_pdf.py` for Cyrillic/Latin PDF rendering)

## Quickstart

1. **Run the bootstrap script** (as `root`, or adjust `HERMES_HOME` / `OPT_HERMES`):
   ```bash
   chmod +x setup.sh
   sudo ./setup.sh
   ```
2. **Configure secrets** (never commit `.env` files):
   - `/root/.hermes/.env` — set `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USERS`.
   - `/opt/hermes/config/telegram.env` — set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (`@ai_and_robots`), `TELEGRAM_CHAT_ID_EN` (`@sa2r_eng`), `TELEGRAM_ADMIN_CHAT_ID`.
   - Replace `YOUR_TELEGRAM_CHAT_ID` in `/root/.hermes/cron/jobs.json` and `/root/.hermes/profiles/trend-analyst/cron/jobs.json`.
3. **Authenticate LLM providers** (Claude via `ANTHROPIC_API_KEY`, or `hermes auth add anthropic --type api-key`):
   ```bash
   hermes auth
   ```
4. **Start the services & cron**:
   ```bash
   hermes webapp --build-only && hermes gateway install   # gateway serves Kanban dispatch, Telegram and the Webapp
   sudo systemctl start editorial-watcher hermes-metrics-exporter
   ```

## Monitoring (Grafana + Prometheus)

The repository includes a pre-provisioned monitoring stack (`infra/monitoring/` + `hermes-metrics-exporter.service`) bound exclusively to `127.0.0.1`:
- **Grafana** (`127.0.0.1:3000`) with auto-provisioned **Hermes Editorial — Operations & Tokens** dashboard:
  - Host RAM, Swap, and `/` SSD usage (`node_exporter` on `127.0.0.1:9100`)
  - SQLite DB sizes (`editorial.db`, `kanban.db`, `state.db` per profile)
  - Kanban tickets by status and profile/assignee (`hermes_kanban_tasks`), plus `candidate_inbox` and RU/EN published post counters
  - Cumulative & hourly LLM token usage and estimated USD cost by model and profile (`hermes_tokens_total`, `hermes_estimated_cost_usd_total`)
- **Access via SSH tunnel**:
  ```bash
  ssh -L 3000:127.0.0.1:3000 hermes-vps
  ```

  Then open `http://localhost:3000` (default login: `admin` / `hermes-local-admin`; override via `/opt/monitoring/.env` with `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD`).

## Hermes Webapp

The gateway serves the Hermes Webapp (replacement for the deprecated Web Dashboard) on `127.0.0.1:9119` only:
```bash
ssh -L 9119:127.0.0.1:9119 hermes-vps
hermes webapp --no-open   # on the VPS: prints a one-use sign-in link, open it locally
```
Or add `hermes-vps` as an **SSH** connection in Hermes Desktop.


## Background Watcher & Scheduled Jobs

`editorial-watcher.service` runs `/opt/hermes/scripts/editorial_watcher.py` continuously with zero LLM token usage:
- Polls RSS/Atom feeds every **15 minutes** (with `ETag` / `If-Modified-Since` and per-source exponential backoff).
- Polls non-RSS and `search:` sources via local **SearXNG** in rotating batches every **60 minutes**.
- Deduplicates candidates into `candidate_inbox` (`editorial.db`) and triggers `hermes -p collector` on an event-driven basis (10 min debounce for `breaking` releases, batched triggers for `normal` items, and backpressure when Kanban `queue` has `>= 6` ready posts).
- Once `editorial-watcher` is active, the legacy 8-hour `editorial-collector` cron job can be disabled or lowered to a daily discovery fallback.

| Profile | Job Name | Schedule | Purpose |
|---|---|---|---|
| `default` (root) | `daily-news-digest` | `0 21 * * *` (Europe/Berlin) | Daily Germany/Russia/World digest to admin Telegram |
| `collector` | `editorial-collector` | Every `480m` (optional fallback) | Legacy/fallback source scan (`prepare_candidates.py`) |
| `publisher` | `editorial-trigger` | Hourly `10:00–22:00` (`no_agent: true`) | Publishes next approved RU/EN post via `run_publish_next.sh` (0 tokens normally; on-demand `claude-haiku-5-5` duplicate judge on suspicious matches) |
| `trend-analyst` | `weekly-trends-digest` | `0 12 * * 6` (Sat 12:00) | Runs 21-day Trend Watch (`ai` → `space` → `robotics`) |
| `systemd` timer | `editorial-cleanup.timer` | Weekly (`Sun 04:00`) | Prunes old Kanban tasks/artifacts, stale sandboxes, `state.db` messages (>14d, keeping token stats), cache, and `journalctl` (`200M`) |

## Security & Secrets

All API keys, bot tokens, `auth.json` OAuth credentials, runtime SQLite databases (`*.db`), and personal Telegram chat IDs are excluded via `.gitignore` and replaced with placeholders in templates.

## CI/CD

GitHub Actions automates validation and deployment via [`.github/workflows/ci.yml`](.github/workflows/ci.yml) and [`.github/workflows/deploy.yml`](.github/workflows/deploy.yml):

- **CI (`ci.yml`)**: Runs on pull requests to `main`, non-`main` branch pushes, and as a pre-deploy gate. It verifies:
  - No symlinks or forbidden runtime/secret files (`.env`, `auth.json`, `*.db`) are tracked in Git.
  - Shell syntax (`bash -n`) and Python syntax (`python3 -m py_compile`).
  - All JSON and YAML files parse cleanly.
  - SQLite schema (`data/schema.sql`) and seed (`data/seed_sources.sql`) initialize cleanly in memory.
  - Secret and hygiene scan passes with no leaked keys, tokens, or personal chat IDs.
- **CD (`deploy.yml` + `deploy.sh`)**: Runs automatically on pushes to `main` (after `ci` passes) and manually via `workflow_dispatch` (with optional `dry_run` and `restart_gateway` inputs). It syncs repository files to `/opt/hermes/.deploy-staging` over SSH and executes `deploy.sh`, which:
  - Updates `scripts/`, `data/tools/`, `data/sources.md`, shared `skills/`, `profiles/` (`SOUL.md`, `profile.yaml`, `config.yaml`, custom skills/scripts, and symlinks), `config/hermes-config.yaml`, and `kanban/board.json`.
  - Applies change-aware infrastructure updates for `.venv-trends` (`requirements-trends.txt`), SearXNG (`docker compose up -d`), the Webapp bundle (`hermes webapp --build-only`), and a `hermes-gateway` restart when the root config changes (skipped while Kanban workers are live unless `--restart-gateway`).
  - Intentionally **preserves** live `.env`, `telegram.env`, `auth.json`, runtime databases (`editorial.db`, `kanban.db`, `state.db`), `memories/`, `sessions/`, bundled skills, and live `cron/jobs.json` files.
  - Runs post-deploy smoke checks (`py_compile`, `editorial.db` query, `systemd` active check, SearXNG HTTP health).

### Required GitHub Repository Secrets

Configure these in **GitHub → Settings → Secrets and variables → Actions**:

| Secret | Value |
|---|---|
| `VPS_HOST` | Target VPS IP or hostname (e.g. `203.0.113.10` or `vps.example.com`) |
| `VPS_USER` | SSH user (`root`) |
| `VPS_SSH_KEY` | Private SSH deploy key authorized on the VPS |
| `VPS_SSH_KNOWN_HOSTS` | `ssh-keyscan -t ed25519 <VPS_HOST>` output |
| `TELEGRAM_ADMIN_CHAT_ID` | *(Optional)* Personal Telegram chat ID scanned by `ci.yml` to prevent accidental commits |
