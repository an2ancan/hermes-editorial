#!/usr/bin/env bash
set -euo pipefail

DRY_RUN=false
RESTART_GATEWAY=false

for arg in "$@"; do
  case "$arg" in
    --dry-run)
      DRY_RUN=true
      ;;
    --restart-gateway|--restart-dashboard)
      RESTART_GATEWAY=true
      ;;
    *)
      echo "Unknown argument: $arg" >&2
      echo "Usage: $0 [--dry-run] [--restart-gateway]" >&2
      exit 2
      ;;
  esac
done

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERMES_HOME="${HERMES_HOME:-/root/.hermes}"
OPT_HERMES="${OPT_HERMES:-/opt/hermes}"
HERMES_BIN="${HERMES_BIN:-/root/.local/bin/hermes}"
WEBAPP_PORT="${WEBAPP_PORT:-9119}"
SEARXNG_DIR="${SEARXNG_DIR:-/opt/searxng}"
MONITORING_DIR="${MONITORING_DIR:-/opt/monitoring}"

RSYNC_OPTS=(-a --exclude='__pycache__' --exclude='*.pyc')
if $DRY_RUN; then
  RSYNC_OPTS+=(--dry-run --itemize-changes)
  echo "=== Hermes Editorial Deploy (DRY RUN) ==="
else
  echo "=== Hermes Editorial Deploy ==="
fi

run_cmd() {
  if $DRY_RUN; then
    echo "[dry-run] $*"
  else
    "$@"
  fi
}

# 1. Scripts & data tools (never --delete; preserve runtime data & DBs)
echo "[1/6] Syncing scripts and data tools..."
WATCHER_SCRIPT_CHANGED=false
if [ ! -e "$OPT_HERMES/scripts/editorial_watcher.py" ] || ! cmp -s "$REPO_DIR/scripts/editorial_watcher.py" "$OPT_HERMES/scripts/editorial_watcher.py"; then
  WATCHER_SCRIPT_CHANGED=true
fi
EXPORTER_SCRIPT_CHANGED=false
if [ ! -e "$OPT_HERMES/scripts/hermes_metrics_exporter.py" ] || ! cmp -s "$REPO_DIR/scripts/hermes_metrics_exporter.py" "$OPT_HERMES/scripts/hermes_metrics_exporter.py"; then
  EXPORTER_SCRIPT_CHANGED=true
fi
run_cmd mkdir -p "$OPT_HERMES/scripts" "$OPT_HERMES/data"
rsync "${RSYNC_OPTS[@]}" "$REPO_DIR/scripts/" "$OPT_HERMES/scripts/"
if $DRY_RUN; then
  echo "[dry-run] chmod +x on synced scripts in $OPT_HERMES/scripts/"
else
  for f in "$REPO_DIR/scripts/"*.py "$REPO_DIR/scripts/"*.sh; do
    [ -e "$f" ] || continue
    chmod +x "$OPT_HERMES/scripts/$(basename "$f")"
  done
fi

rsync "${RSYNC_OPTS[@]}" "$REPO_DIR/data/tools/" "$OPT_HERMES/data/"
if [ ! -e "$OPT_HERMES/data/sources.md" ] || ! cmp -s "$REPO_DIR/data/sources.md" "$OPT_HERMES/data/sources.md"; then
  run_cmd cp "$REPO_DIR/data/sources.md" "$OPT_HERMES/data/sources.md"
fi

if [ -f "$OPT_HERMES/data/editorial.db" ]; then
  echo "  -> Registering Y Combinator Blog RSS..."
  run_cmd python3 - "$OPT_HERMES/data/editorial.db" <<'PYTHON'
import sqlite3
import sys
from pathlib import Path

db_uri = Path(sys.argv[1]).resolve().as_uri() + "?mode=rw"
with sqlite3.connect(db_uri, uri=True, timeout=30) as conn:
    conn.execute("""
        INSERT INTO editorial_sources (name, url, category)
        VALUES ('Y Combinator Blog', 'https://www.ycombinator.com/blog/rss', 'media_triggers')
        ON CONFLICT(url) DO NOTHING;
    """)
PYTHON
fi

# 2. Shared editorial skills
echo "[2/6] Syncing shared editorial skills..."
run_cmd mkdir -p "$HERMES_HOME/skills/editorial"
rsync "${RSYNC_OPTS[@]}" --delete "$REPO_DIR/skills/editorial/" "$HERMES_HOME/skills/editorial/"
if [ ! -e "$HERMES_HOME/skills/telegram-news-author.md" ] || ! cmp -s "$REPO_DIR/skills/telegram-news-author.md" "$HERMES_HOME/skills/telegram-news-author.md"; then
  run_cmd cp "$REPO_DIR/skills/telegram-news-author.md" "$HERMES_HOME/skills/telegram-news-author.md"
fi

# 3. Profiles (never touch cron/jobs.json, .env, auth.json, memories/, sessions/, or bundled skills)
echo "[3/6] Syncing profiles..."
for prof_dir in "$REPO_DIR/profiles/"*; do
  [ -d "$prof_dir" ] || continue
  prof="$(basename "$prof_dir")"
  target_prof="$HERMES_HOME/profiles/$prof"
  run_cmd mkdir -p "$target_prof"

  for fname in SOUL.md profile.yaml config.yaml; do
    if [ -f "$prof_dir/$fname" ]; then
      if [ ! -e "$target_prof/$fname" ] || ! cmp -s "$prof_dir/$fname" "$target_prof/$fname"; then
        run_cmd cp "$prof_dir/$fname" "$target_prof/$fname"
      fi
    fi
  done

  if [ -d "$prof_dir/scripts" ] && [ ! -L "$prof_dir/scripts" ]; then
    run_cmd mkdir -p "$target_prof/scripts"
    rsync "${RSYNC_OPTS[@]}" "$prof_dir/scripts/" "$target_prof/scripts/"
    if $DRY_RUN; then
      echo "[dry-run] chmod +x on files in $target_prof/scripts/"
    else
      find "$target_prof/scripts" -maxdepth 1 -type f -exec chmod +x {} +
    fi
  fi

  if [ -d "$prof_dir/skills" ]; then
    run_cmd mkdir -p "$target_prof/skills"
    for sk_dir in "$prof_dir/skills/"*/; do
      [ -d "$sk_dir" ] || continue
      sk="$(basename "$sk_dir")"
      run_cmd mkdir -p "$target_prof/skills/$sk"
      rsync "${RSYNC_OPTS[@]}" --delete "$sk_dir" "$target_prof/skills/$sk/"
    done
  fi
done

for prof in collector fact-checker final-redactor info-summarizer post-writer; do
  target_prof="$HERMES_HOME/profiles/$prof"
  run_cmd mkdir -p "$target_prof/skills"
  run_cmd ln -sfn "$OPT_HERMES/data" "$target_prof/editorial_data"
  run_cmd ln -sfn "$OPT_HERMES/scripts" "$target_prof/scripts"
  run_cmd ln -sfn "$HERMES_HOME/skills/editorial" "$target_prof/skills/editorial"
  if [ ! -e "$target_prof/skills/telegram-news-author.md" ] || ! cmp -s "$REPO_DIR/skills/telegram-news-author.md" "$target_prof/skills/telegram-news-author.md"; then
    run_cmd cp "$REPO_DIR/skills/telegram-news-author.md" "$target_prof/skills/telegram-news-author.md"
  fi
done

# 4. Root config & kanban board
echo "[4/6] Syncing root config and kanban board..."
ROOT_CONFIG_CHANGED=false
if [ ! -e "$HERMES_HOME/config.yaml" ] || ! cmp -s "$REPO_DIR/config/hermes-config.yaml" "$HERMES_HOME/config.yaml"; then
  ROOT_CONFIG_CHANGED=true
  run_cmd cp "$REPO_DIR/config/hermes-config.yaml" "$HERMES_HOME/config.yaml"
fi

run_cmd mkdir -p "$HERMES_HOME/kanban/boards/editorial"
if [ ! -e "$HERMES_HOME/kanban/boards/editorial/board.json" ] || ! cmp -s "$REPO_DIR/kanban/board.json" "$HERMES_HOME/kanban/boards/editorial/board.json"; then
  run_cmd cp "$REPO_DIR/kanban/board.json" "$HERMES_HOME/kanban/boards/editorial/board.json"
fi
run_cmd ln -sfn "$OPT_HERMES/data" "$HERMES_HOME/editorial_data"
run_cmd ln -sfn "$OPT_HERMES/scripts" "$HERMES_HOME/scripts"

# 5. Change-aware infrastructure updates
echo "[5/6] Checking infrastructure (venv, SearXNG, systemd)..."
REQ_HASH="$(sha256sum "$REPO_DIR/infra/requirements-trends.txt" | awk '{print $1}')"
STAMP_FILE="$OPT_HERMES/.venv-trends/.requirements.sha256"
CURRENT_HASH=""
if [ -f "$STAMP_FILE" ]; then
  CURRENT_HASH="$(cat "$STAMP_FILE")"
fi

if [ "$REQ_HASH" != "$CURRENT_HASH" ]; then
  if $DRY_RUN; then
    echo "[dry-run] Would update Python packages in $OPT_HERMES/.venv-trends (hash changed: ${CURRENT_HASH:-none} -> $REQ_HASH)"
  else
    if [ ! -d "$OPT_HERMES/.venv-trends" ]; then
      python3 -m venv "$OPT_HERMES/.venv-trends"
    fi
    "$OPT_HERMES/.venv-trends/bin/pip" install -r "$REPO_DIR/infra/requirements-trends.txt" -q
    printf '%s\n' "$REQ_HASH" > "$STAMP_FILE"
  fi
else
  echo "  -> .venv-trends requirements unchanged ($REQ_HASH)"
fi

SEARXNG_CHANGED=false
if [ ! -e "$SEARXNG_DIR/docker-compose.yml" ] || ! cmp -s "$REPO_DIR/infra/searxng/docker-compose.yml" "$SEARXNG_DIR/docker-compose.yml"; then
  SEARXNG_CHANGED=true
fi
if [ ! -e "$SEARXNG_DIR/config/settings.yml" ] || ! cmp -s "$REPO_DIR/infra/searxng/config/settings.yml" "$SEARXNG_DIR/config/settings.yml"; then
  SEARXNG_CHANGED=true
fi
if $SEARXNG_CHANGED; then
  run_cmd mkdir -p "$SEARXNG_DIR/config"
  run_cmd cp "$REPO_DIR/infra/searxng/docker-compose.yml" "$SEARXNG_DIR/docker-compose.yml"
  run_cmd cp "$REPO_DIR/infra/searxng/config/settings.yml" "$SEARXNG_DIR/config/settings.yml"
  if command -v docker >/dev/null 2>&1; then
    run_cmd docker compose -f "$SEARXNG_DIR/docker-compose.yml" up -d
  else
    echo "  -> Warning: docker not found; skipped searxng compose up"
  fi
else
  echo "  -> SearXNG config unchanged"
fi

MONITORING_CHANGED=false
if [ ! -d "$MONITORING_DIR" ]; then
  MONITORING_CHANGED=true
elif [ -n "$(rsync -a --delete --exclude='.env' --dry-run --itemize-changes "$REPO_DIR/infra/monitoring/" "$MONITORING_DIR/")" ]; then
  MONITORING_CHANGED=true
fi

if $MONITORING_CHANGED; then
  run_cmd mkdir -p "$MONITORING_DIR"
  rsync "${RSYNC_OPTS[@]}" --delete --exclude='.env' "$REPO_DIR/infra/monitoring/" "$MONITORING_DIR/"
  if command -v docker >/dev/null 2>&1; then
    run_cmd docker compose -f "$MONITORING_DIR/docker-compose.yml" up -d
  else
    echo "  -> Warning: docker not found; skipped monitoring compose up"
  fi
else
  echo "  -> Monitoring config unchanged"
  if command -v docker >/dev/null 2>&1; then
    for cname in hermes-node-exporter hermes-prometheus hermes-grafana; do
      if [ "$(docker inspect -f '{{.State.Running}}' "$cname" 2>/dev/null || echo false)" != "true" ]; then
        run_cmd docker compose -f "$MONITORING_DIR/docker-compose.yml" up -d
        break
      fi
    done
  fi
fi

WATCHER_UNIT_CHANGED=false
WATCHER_UNIT_DEST="/etc/systemd/system/editorial-watcher.service"
EXPORTER_UNIT_CHANGED=false
EXPORTER_UNIT_DEST="/etc/systemd/system/hermes-metrics-exporter.service"
if [ -d /etc/systemd/system ]; then
  # The legacy Web Dashboard is replaced by the gateway-served Webapp (webapp.* in config.yaml).
  # Retire its system unit so it never competes with the Webapp for the port.
  LEGACY_DASHBOARD_UNIT="/etc/systemd/system/hermes-dashboard.service"
  if [ -e "$LEGACY_DASHBOARD_UNIT" ]; then
    echo "  -> Retiring legacy hermes-dashboard.service (replaced by gateway Webapp)"
    run_cmd systemctl disable --now hermes-dashboard.service
    run_cmd rm -f "$LEGACY_DASHBOARD_UNIT"
    run_cmd systemctl daemon-reload
    RESTART_GATEWAY=true
  fi

  # Webapp bundle: no-op (~10s) when its build receipt is current, rebuilds after Hermes updates.
  run_cmd "$HERMES_BIN" webapp --build-only

  if $RESTART_GATEWAY; then
    run_cmd "$HERMES_BIN" gateway restart --yes
  elif $ROOT_CONFIG_CHANGED; then
    # Never interrupt live Kanban workers on an ordinary deploy: without --yes the restart
    # refuses (no TTY) while work is running. Re-run with --restart-gateway to force it.
    if ! run_cmd "$HERMES_BIN" gateway restart </dev/null; then
      echo "  -> WARNING: gateway busy, restart skipped; root config applies on next restart (deploy --restart-gateway)"
    fi
  else
    echo "  -> hermes-gateway restart not needed"
  fi

  if [ ! -e "$WATCHER_UNIT_DEST" ] || ! cmp -s "$REPO_DIR/infra/systemd/editorial-watcher.service" "$WATCHER_UNIT_DEST"; then
    WATCHER_UNIT_CHANGED=true
    run_cmd cp "$REPO_DIR/infra/systemd/editorial-watcher.service" "$WATCHER_UNIT_DEST"
    run_cmd systemctl daemon-reload
    run_cmd systemctl enable editorial-watcher.service
  fi

  if $WATCHER_UNIT_CHANGED || $WATCHER_SCRIPT_CHANGED || ! systemctl is-active --quiet editorial-watcher; then
    run_cmd systemctl restart editorial-watcher
  else
    echo "  -> editorial-watcher restart not needed"
  fi

  if [ ! -e "$EXPORTER_UNIT_DEST" ] || ! cmp -s "$REPO_DIR/infra/systemd/hermes-metrics-exporter.service" "$EXPORTER_UNIT_DEST"; then
    EXPORTER_UNIT_CHANGED=true
    run_cmd cp "$REPO_DIR/infra/systemd/hermes-metrics-exporter.service" "$EXPORTER_UNIT_DEST"
    run_cmd systemctl daemon-reload
    run_cmd systemctl enable hermes-metrics-exporter.service
  fi

  if $EXPORTER_UNIT_CHANGED || $EXPORTER_SCRIPT_CHANGED || ! systemctl is-active --quiet hermes-metrics-exporter; then
    run_cmd systemctl restart hermes-metrics-exporter
  else
    echo "  -> hermes-metrics-exporter restart not needed"
  fi

  CLEANUP_UNIT_CHANGED=false
  CLEANUP_SVC_DEST="/etc/systemd/system/editorial-cleanup.service"
  CLEANUP_TMR_DEST="/etc/systemd/system/editorial-cleanup.timer"
  if [ ! -e "$CLEANUP_SVC_DEST" ] || ! cmp -s "$REPO_DIR/infra/systemd/editorial-cleanup.service" "$CLEANUP_SVC_DEST"; then
    CLEANUP_UNIT_CHANGED=true
    run_cmd cp "$REPO_DIR/infra/systemd/editorial-cleanup.service" "$CLEANUP_SVC_DEST"
  fi
  if [ ! -e "$CLEANUP_TMR_DEST" ] || ! cmp -s "$REPO_DIR/infra/systemd/editorial-cleanup.timer" "$CLEANUP_TMR_DEST"; then
    CLEANUP_UNIT_CHANGED=true
    run_cmd cp "$REPO_DIR/infra/systemd/editorial-cleanup.timer" "$CLEANUP_TMR_DEST"
  fi
  if $CLEANUP_UNIT_CHANGED; then
    run_cmd systemctl daemon-reload
  fi
  if $CLEANUP_UNIT_CHANGED || ! systemctl is-active --quiet editorial-cleanup.timer; then
    run_cmd systemctl enable --now editorial-cleanup.timer
  else
    echo "  -> editorial-cleanup.timer already active"
  fi
fi

# 6. Post-deploy smoke checks
echo "[6/6] Running smoke checks..."
if $DRY_RUN; then
  echo "[dry-run] Skipping py_compile on remote target files (not written in dry-run)"
else
  DEPLOYED_PY=()
  for f in "$REPO_DIR/scripts/"*.py; do
    [ -e "$f" ] || continue
    DEPLOYED_PY+=("$OPT_HERMES/scripts/$(basename "$f")")
  done
  if [ "${#DEPLOYED_PY[@]}" -gt 0 ]; then
    python3 -m py_compile "${DEPLOYED_PY[@]}"
  fi
  echo "  -> Deployed Python scripts compiled OK (${#DEPLOYED_PY[@]} files)"
fi

if [ -f "$OPT_HERMES/data/editorial.db" ]; then
  python3 - "$OPT_HERMES/data/editorial.db" << "EOF"
import sqlite3, sys
conn = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
count = conn.execute("SELECT count(*) FROM editorial_sources").fetchone()[0]
print(f"  -> editorial.db OK (editorial_sources={count})")
EOF
else
  echo "  -> Warning: $OPT_HERMES/data/editorial.db not found"
fi

if command -v systemctl >/dev/null 2>&1; then
  if $DRY_RUN; then
    echo "  -> [dry-run] Skipping Webapp check"
  else
    WEBAPP_UP=false
    for _ in $(seq 1 24); do
      if curl -sf -o /dev/null --max-time 3 "http://127.0.0.1:${WEBAPP_PORT}/"; then
        WEBAPP_UP=true
        break
      fi
      sleep 5
    done
    if $WEBAPP_UP; then
      echo "  -> gateway Webapp answers on 127.0.0.1:${WEBAPP_PORT}"
    else
      echo "ERROR: gateway Webapp is not answering on 127.0.0.1:${WEBAPP_PORT}" >&2
      exit 1
    fi
  fi
  if systemctl is-active --quiet editorial-watcher; then
    echo "  -> editorial-watcher.service is active"
  elif $DRY_RUN; then
    echo "  -> [dry-run] editorial-watcher.service not yet active on host"
  else
    echo "ERROR: editorial-watcher.service is not active" >&2
    exit 1
  fi
  if systemctl is-active --quiet hermes-metrics-exporter; then
    echo "  -> hermes-metrics-exporter.service is active"
  elif $DRY_RUN; then
    echo "  -> [dry-run] hermes-metrics-exporter.service not yet active on host"
  else
    echo "ERROR: hermes-metrics-exporter.service is not active" >&2
    exit 1
  fi
  if systemctl is-active --quiet editorial-cleanup.timer; then
    echo "  -> editorial-cleanup.timer is active"
  elif $DRY_RUN; then
    echo "  -> [dry-run] editorial-cleanup.timer not yet active on host"
  else
    echo "ERROR: editorial-cleanup.timer is not active" >&2
    exit 1
  fi
fi

wait_http_ok() {
  local url="$1"
  local max_attempts="$2"
  local delay_sec="$3"
  local attempt=1
  while [ "$attempt" -le "$max_attempts" ]; do
    if curl -fs -o /dev/null "$url"; then
      return 0
    fi
    sleep "$delay_sec"
    attempt=$((attempt + 1))
  done
  return 1
}

if command -v curl >/dev/null 2>&1; then
  curl -fsS -o /dev/null http://127.0.0.1:8888/
  echo "  -> SearXNG HTTP health OK (127.0.0.1:8888)"
  if $DRY_RUN; then
    if curl -fs -o /dev/null http://127.0.0.1:9108/healthz; then
      echo "  -> Metrics exporter HTTP health OK (127.0.0.1:9108)"
    else
      echo "  -> [dry-run] Metrics exporter not yet listening on 127.0.0.1:9108"
    fi
    if curl -fs -o /dev/null http://127.0.0.1:9090/-/healthy; then
      echo "  -> Prometheus HTTP health OK (127.0.0.1:9090)"
    else
      echo "  -> [dry-run] Prometheus not yet listening on 127.0.0.1:9090"
    fi
    if curl -fs -o /dev/null http://127.0.0.1:3000/api/health; then
      echo "  -> Grafana HTTP health OK (127.0.0.1:3000)"
    else
      echo "  -> [dry-run] Grafana not yet listening on 127.0.0.1:3000"
    fi
  else
    if wait_http_ok "http://127.0.0.1:9108/healthz" 10 1; then
      echo "  -> Metrics exporter HTTP health OK (127.0.0.1:9108)"
    else
      echo "ERROR: Metrics exporter health check failed (127.0.0.1:9108)" >&2
      exit 1
    fi
    if wait_http_ok "http://127.0.0.1:9090/-/healthy" 15 2; then
      echo "  -> Prometheus HTTP health OK (127.0.0.1:9090)"
    else
      echo "ERROR: Prometheus health check failed (127.0.0.1:9090)" >&2
      exit 1
    fi
    if wait_http_ok "http://127.0.0.1:3000/api/health" 20 2; then
      echo "  -> Grafana HTTP health OK (127.0.0.1:3000)"
    else
      echo "ERROR: Grafana health check failed (127.0.0.1:3000)" >&2
      exit 1
    fi
  fi
fi

echo "=== Deploy complete ==="
