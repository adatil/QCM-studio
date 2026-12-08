#!/usr/bin/env bash
# Lance l'interface Web locale de QCM Studio (127.0.0.1 uniquement).
# Usage : ./run_web.sh [--port 8765] [--no-browser]
set -euo pipefail
cd "$(dirname "$0")"
exec .venv/bin/python -m web "$@"
