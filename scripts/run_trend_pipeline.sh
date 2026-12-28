#!/usr/bin/env bash
set -euo pipefail
/usr/bin/python3 /opt/hermes/scripts/trend_pipeline.py 2>&1 | tee -a /var/log/hermes_trends.log
