#!/bin/bash
# Lance l'interface Web locale de QCM Studio (127.0.0.1 uniquement).
# Usage : ./run.sh [--port 8765] [--no-browser]
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"
exec "$DIR/.venv/bin/python" -m web "$@"
