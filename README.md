# Hermes Editorial (`@ai_and_robots` / `@sa2r_eng`)

Reproducible multi-agent editorial pipeline built on [Hermes Agent](https://github.com/NousResearch/hermes-agent) (`v0.23.4`, commit `8fc0374447`).
It automates source harvesting, freshness & duplicate filtering, fact-checking, bilingual (RU + EN) Telegram post authoring, redaction, scheduled publishing, and weekly **Trend Watch** PDF digests + Reddit drafts.

## Repository Layout

- `profiles/` — 10 specialized Hermes agent profiles (`SOUL.md`, `config.yaml`, `profile.yaml`, `cron/jobs.json`, and profile-specific skills):
  - **News pipeline**: `collector` → `info-summarizer` → `fact-checker` → `post-writer` → `final-redactor` → `publisher`
  - **Weekly Trend Watch**: `trend-analyst`, `trend-reviewer`
  - **Support**: `scout`, `verifier`
- `skills/` — Shared editorial skills (`editorial/*` and `telegram-news-author.md`).
- `scripts/` — Python & Bash automation scripts deployed to `/opt/hermes/scripts/` (candidate prep, Kanban handoff/reject, post linter, FTS5 memory tool, Telegram publisher, Reddit draft generator, and Trend Watch pipeline).
- `data/` — SQLite schema (`schema.sql`), curated source seed (`seed_sources.sql`, `sources.md`), and DB check utilities (`data/tools/`).
- `config/` — Sanitized root Hermes config (`hermes-config.yaml`) and `telegram.env.example`.
- `cron/` — Root scheduled jobs (`daily-news-digest`).
- `kanban/` — Editorial Kanban board definition (`board.json`).
- `infra/` — Local SearXNG (`docker-compose.yml` + `settings.yml`), `systemd` unit (`hermes-dashboard.service`), and pinned Python requirements (`requirements-trends.txt`) for `/opt/hermes/.venv-trends`.
- `setup.sh` — Idempotent bootstrap script for Ubuntu hosts.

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
   - `/root/.hermes/.env` — set `OPENROUTER_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USERS`.
   - `/opt/hermes/config/telegram.env` — set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (`@ai_and_robots`), `TELEGRAM_CHAT_ID_EN` (`@sa2r_eng`), `TELEGRAM_ADMIN_CHAT_ID`.
   - Replace `YOUR_TELEGRAM_CHAT_ID` in `/root/.hermes/cron/jobs.json` and `/root/.hermes/profiles/trend-analyst/cron/jobs.json`.
3. **Authenticate LLM providers** (if using OpenAI Codex fallback or image generation):
   ```bash
   hermes auth
   ```
4. **Start the dashboard & cron**:
   ```bash
   sudo systemctl start hermes-dashboard
   ```

## Scheduled Jobs

| Profile | Job Name | Schedule | Purpose |
|---|---|---|---|
| `default` (root) | `daily-news-digest` | `0 21 * * *` (Europe/Berlin) | Daily Germany/Russia/World digest to admin Telegram |
| `collector` | `editorial-collector` | Every `480m` (8h) | Harvests RSS/arXiv/GitHub/web sources (<72h) and creates Kanban tickets |
| `publisher` | `editorial-trigger` | Hourly `10:00–22:00` | Publishes next approved RU/EN post from Kanban |
| `trend-analyst` | `weekly-trends-digest` | `0 12 * * 6` (Sat 12:00) | Runs 21-day Trend Watch (`ai` → `space` → `robotics`) |

## Security & Secrets

All API keys, bot tokens, `auth.json` OAuth credentials, runtime SQLite databases (`*.db`), and personal Telegram chat IDs are excluded via `.gitignore` and replaced with placeholders in templates.
