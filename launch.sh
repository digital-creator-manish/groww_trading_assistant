#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

if [[ ! -d ".venv" ]]; then
  echo "Virtual environment (.venv) not found. Creating it now..."
  python3 -P -m venv .venv
  source .venv/bin/activate
  pip install -r requirements.txt
  playwright install chromium
else
  source .venv/bin/activate
fi

DASHBOARD_PID=""
cleanup() {
  if [[ -n "$DASHBOARD_PID" ]] && kill -0 "$DASHBOARD_PID" 2>/dev/null; then
    kill "$DASHBOARD_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

start_dashboard() {
  python dashboard.py --port 8501 >/dev/null 2>&1 &
  DASHBOARD_PID=$!
  echo "Dashboard started at http://127.0.0.1:8501"
  if command -v xdg-open >/dev/null 2>&1; then
    xdg-open "http://127.0.0.1:8501" >/dev/null 2>&1 || true
  fi
}

echo "=============================================="
echo "  Groww Trading Assistant Launcher (₹2,500)"
echo "=============================================="
echo "1) Dry Run + Dashboard (Safe test, no real orders)"
echo "2) Dry Run After-Hours + Dashboard (--ignore-market-hours)"
echo "3) Live Trading + Dashboard (09:15-15:30 IST, real orders)"
echo "4) Open Dashboard Only (http://127.0.0.1:8501)"
echo "5) Exit"
echo ""
read -rp "Choose an option [1-5]: " choice

case "$choice" in
  1)
    start_dashboard
    python main.py --dry-run --budget 2500
    ;;
  2)
    start_dashboard
    python main.py --dry-run --ignore-market-hours --budget 2500
    ;;
  3)
    read -rp "Are you sure you want to start LIVE trading (budget ₹2500)? [yes/N]: " confirm
    if [[ "$confirm" == "yes" ]]; then
      start_dashboard
      python main.py --budget 2500
    else
      echo "Cancelled."
    fi
    ;;
  4)
    echo "Dashboard running at http://127.0.0.1:8501 (Press Ctrl+C to stop)"
    python dashboard.py --port 8501
    ;;
  5)
    echo "Bye!"
    ;;
  *)
    echo "Invalid option."
    exit 1
    ;;
esac
