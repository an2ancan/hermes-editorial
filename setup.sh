#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERMES_HOME="${HERMES_HOME:-/root/.hermes}"
OPT_HERMES="${OPT_HERMES:-/opt/hermes}"
SEARXNG_DIR="${SEARXNG_DIR:-/opt/searxng}"
MONITORING_DIR="${MONITORING_DIR:-/opt/monitoring}"

echo "=== Hermes Editorial Bootstrap ==="
echo "Repo:        $REPO_DIR"
echo "HERMES_HOME: $HERMES_HOME"
echo "OPT_HERMES:  $OPT_HERMES"

# 1. System packages
if command -v apt-get >/dev/null 2>&1; then
  echo "[1/7] Checking system packages..."
  apt-get update -qq
  apt-get install -y -qq sqlite3 git curl fonts-dejavu-core python3 python3-venv python3-pip
fi

# 2. Directory structure
echo "[2/7] Creating directories..."
mkdir -p "$OPT_HERMES"/{scripts,config,data/{images,posts,raw,articles},tmp_trends}
mkdir -p "$HERMES_HOME"/{skills,profiles,cron,kanban/boards/editorial}

# 3. Copy scripts, data tools, and configs
echo "[3/7] Syncing scripts, data, and configs..."
cp -a "$REPO_DIR/scripts/." "$OPT_HERMES/scripts/"
chmod +x "$OPT_HERMES/scripts/"*.py "$OPT_HERMES/scripts/"*.sh 2>/dev/null || true

cp -a "$REPO_DIR/data/tools/." "$OPT_HERMES/data/"
cp -a "$REPO_DIR/data/sources.md" "$OPT_HERMES/data/sources.md"

if [ ! -f "$OPT_HERMES/config/telegram.env" ]; then
  cp "$REPO_DIR/config/telegram.env.example" "$OPT_HERMES/config/telegram.env"
  echo "  -> Created $OPT_HERMES/config/telegram.env from template (fill in secrets!)"
fi

if [ ! -f "$HERMES_HOME/.env" ]; then
  cp "$REPO_DIR/.env.example" "$HERMES_HOME/.env"
  echo "  -> Created $HERMES_HOME/.env from template (fill in secrets!)"
fi

cp "$REPO_DIR/config/hermes-config.yaml" "$HERMES_HOME/config.yaml"

# 4. Initialize editorial.db if missing
if [ ! -f "$OPT_HERMES/data/editorial.db" ]; then
  echo "[4/7] Initializing $OPT_HERMES/data/editorial.db..."
  sqlite3 "$OPT_HERMES/data/editorial.db" < "$REPO_DIR/data/schema.sql"
  sqlite3 "$OPT_HERMES/data/editorial.db" < "$REPO_DIR/data/seed_sources.sql"
else
  echo "[4/7] $OPT_HERMES/data/editorial.db already exists, skipping init."
fi

# 5. Python venv for weekly trend pipeline
echo "[5/7] Setting up Python venv at $OPT_HERMES/.venv-trends..."
if [ ! -d "$OPT_HERMES/.venv-trends" ]; then
  python3 -m venv "$OPT_HERMES/.venv-trends"
fi
"$OPT_HERMES/.venv-trends/bin/pip" install --upgrade pip -q
"$OPT_HERMES/.venv-trends/bin/pip" install -r "$REPO_DIR/infra/requirements-trends.txt" -q

# 6. Sync skills, profiles, cron, and kanban board
echo "[6/7] Syncing skills, profiles, cron, and kanban board..."
cp -a "$REPO_DIR/skills/." "$HERMES_HOME/skills/"
cp -a "$REPO_DIR/profiles/." "$HERMES_HOME/profiles/"
cp "$REPO_DIR/cron/jobs.json" "$HERMES_HOME/cron/jobs.json"
cp "$REPO_DIR/kanban/board.json" "$HERMES_HOME/kanban/boards/editorial/board.json"
echo "editorial" > "$HERMES_HOME/kanban/current"

# Symlinks expected by scripts & profiles
ln -sfn "$OPT_HERMES/data" "$HERMES_HOME/editorial_data"
ln -sfn "$OPT_HERMES/scripts" "$HERMES_HOME/scripts"

for prof in collector fact-checker final-redactor info-summarizer post-writer; do
  mkdir -p "$HERMES_HOME/profiles/$prof/skills"
  ln -sfn "$OPT_HERMES/data" "$HERMES_HOME/profiles/$prof/editorial_data"
  ln -sfn "$OPT_HERMES/scripts" "$HERMES_HOME/profiles/$prof/scripts"
  ln -sfn "$HERMES_HOME/skills/editorial" "$HERMES_HOME/profiles/$prof/skills/editorial"
  cp -a "$REPO_DIR/skills/telegram-news-author.md" "$HERMES_HOME/profiles/$prof/skills/telegram-news-author.md"
done

# 7. Infrastructure: SearXNG + Monitoring + Docker sandbox image + systemd
echo "[7/7] Configuring SearXNG, monitoring, and systemd..."
mkdir -p "$SEARXNG_DIR/config" "$MONITORING_DIR"
cp "$REPO_DIR/infra/searxng/docker-compose.yml" "$SEARXNG_DIR/docker-compose.yml"
cp "$REPO_DIR/infra/searxng/config/settings.yml" "$SEARXNG_DIR/config/settings.yml"
cp -a "$REPO_DIR/infra/monitoring/." "$MONITORING_DIR/"

if command -v docker >/dev/null 2>&1; then
  docker pull nousresearch/hermes-sandbox:desktop || true
  docker compose -f "$SEARXNG_DIR/docker-compose.yml" up -d || true
  docker compose -f "$MONITORING_DIR/docker-compose.yml" up -d || true
else
  echo "  -> Docker not found; install Docker to run SearXNG, monitoring, and hermes-sandbox."
fi

if [ -d /etc/systemd/system ]; then
  cp "$REPO_DIR/infra/systemd/hermes-dashboard.service" /etc/systemd/system/hermes-dashboard.service
  cp "$REPO_DIR/infra/systemd/editorial-watcher.service" /etc/systemd/system/editorial-watcher.service
  cp "$REPO_DIR/infra/systemd/hermes-metrics-exporter.service" /etc/systemd/system/hermes-metrics-exporter.service
  cp "$REPO_DIR/infra/systemd/editorial-cleanup.service" /etc/systemd/system/editorial-cleanup.service
  cp "$REPO_DIR/infra/systemd/editorial-cleanup.timer" /etc/systemd/system/editorial-cleanup.timer
  systemctl daemon-reload || true
  systemctl enable hermes-dashboard.service || true
  systemctl enable editorial-watcher.service || true
  systemctl enable hermes-metrics-exporter.service || true
  systemctl enable --now editorial-cleanup.timer || true
fi

echo "=== Setup complete! ==="
echo "Next steps:"
echo "  1. Install Hermes Agent if not installed: https://github.com/NousResearch/hermes-agent (commit 8fc0374447)"
echo "  2. Edit $HERMES_HOME/.env and $OPT_HERMES/config/telegram.env with your API keys & Telegram tokens"
echo "  3. Replace YOUR_TELEGRAM_CHAT_ID in $HERMES_HOME/cron/jobs.json and $HERMES_HOME/profiles/trend-analyst/cron/jobs.json"
echo "  4. Authenticate providers (e.g. hermes auth) and start: systemctl start hermes-dashboard editorial-watcher hermes-metrics-exporter"
