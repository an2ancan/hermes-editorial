#!/usr/bin/env bash
set -euo pipefail
/usr/bin/python3 /opt/hermes/scripts/publish_next_approved.py 2>&1 | tee -a /var/log/hermes_publisher.log
