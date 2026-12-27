#!/usr/bin/env bash
# Hermes CCTV — daemon control (restart / update)
# Called by the Hermes skill when user sends /cctv restart or /cctv update.
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ACTION="${1:-}"

usage() {
    echo "Usage: daemon-ctl.sh [restart|update]"
    exit 1
}

case "$ACTION" in
    restart)
        bash "$PROJECT_DIR/hermes-cctv" restart
        ;;
    update)
        echo "Pulling latest changes..."
        cd "$PROJECT_DIR"
        git pull 2>&1 || { echo "git pull failed"; exit 1; }
        echo ""
        echo "Reinstalling dependencies..."
        if [ -x "$PROJECT_DIR/venv/bin/python3" ]; then
            "$PROJECT_DIR/venv/bin/python3" -m pip install -q -e "$PROJECT_DIR" 2>&1 || true
        fi
        echo ""
        bash "$PROJECT_DIR/hermes-cctv" restart
        if ! cmp -s "$PROJECT_DIR/plugins/hermes-cctv/__init__.py" "$HOME/.hermes/plugins/hermes-cctv/__init__.py"; then
            echo "  ⚠ New chat commands: run 'bash setup.sh --hermes-only', then 'hermes gateway restart'"
        fi
        ;;
    *)
        usage
        ;;
esac
