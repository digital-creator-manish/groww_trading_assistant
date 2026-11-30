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
echo "1) Intraday Dry Run + Dashboard (Safe test, --intraday)"
echo "2) Intraday LIVE Trading + Dashboard (09:15-15:30 IST, --intraday)"
echo "3) Swing (Delivery) Dry Run + Dashboard"
echo "4) Swing (Delivery) LIVE Trading + Dashboard"
echo "5) After-Hours Dry Run + Dashboard (--ignore-market-hours)"
echo "6) Open Dashboard Only (http://127.0.0.1:8501)"
echo "7) Exit"
echo ""
read -rp "Choose an option [1-7]: " choice

case "$choice" in
  1)
    start_dashboard
    python main.py --dry-run --intraday --budget 2500
    ;;
  2)
    read -rp "Start LIVE INTRADAY trading (budget ₹2500, auto square-off 15:10 IST)? [yes/N]: " confirm
    if [[ "$confirm" == "yes" ]]; then
      start_dashboard
      python main.py --intraday --budget 2500
    else
      echo "Cancelled."
    fi
    ;;
  3)
    start_dashboard
    python main.py --dry-run --budget 2500
    ;;
  4)
    read -rp "Start LIVE SWING trading (budget ₹2500)? [yes/N]: " confirm
    if [[ "$confirm" == "yes" ]]; then
      start_dashboard
      python main.py --budget 2500
    else
      echo "Cancelled."
    fi
    ;;
  5)
    start_dashboard
    python main.py --dry-run --intraday --ignore-market-hours --budget 2500
    ;;
  6)
    echo "Dashboard running at http://127.0.0.1:8501 (Press Ctrl+C to stop)"
    python dashboard.py --port 8501
    ;;
  7)
    echo "Bye!"
    ;;
  *)
    echo "Invalid option."
    exit 1
    ;;
esac
