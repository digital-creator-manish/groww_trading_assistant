# Groww Trading Assistant (Playwright)

Modular Python trading assistant using Playwright (`sync_api`) with persistent Chromium session state (`./browser_profile`), daily trade cap persistence (`trade_state.json`), semantic locators, a decoupled signal engine, and screenshot audit logging.

## Project Structure

- `main.py` — Launches Chromium via `launch_persistent_context`, checks Groww login state (pausing for manual login/2FA/PIN if needed), enforces `09:15–15:30 IST` market hours, and runs the monitoring loop (`--dry-run` supported).
- `state.py` — Atomic `trade_state.json` persistence keyed by `YYYY-MM-DD` (IST) enforcing a hard cap of **3 trades per day** across restarts.
- `selectors.py` — Semantic Playwright locators (`get_by_role`, `get_by_text`, `get_by_placeholder`, `get_by_test_id`) isolated from business logic.
- `strategy.py` — Decoupled signal engine returning `BUY`, `SELL`, or `HOLD` with `symbol`, `quantity`, `order_type` (`Market` or `Limit`), and `stop_loss`.
- `executor.py` — Human-paced UI interaction, order confirmation verification, and timestamped screenshots in `./logs/screenshots/`.
- `dashboard.py` — Local web dashboard (`http://127.0.0.1:8501`) showing dry runs, live orders, open positions, screenshots, and logs in one place.

## Setup

```bash
python3 -P -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

## Usage

Dry run with the default 10-symbol watchlist:

```bash
python main.py --dry-run
```

Dry run with a custom watchlist or `watchlist.txt`:

```bash
python main.py --dry-run --watchlist RELIANCE,TCS,INFY,HDFCBANK,SBIN
python main.py --dry-run --watchlist-file watchlist.txt
```

Dedicated **Intraday** mode (`+1.5%` TP, `-1%` SL, no new buys after `14:45 IST`, auto square-off at `15:10 IST`):

```bash
python main.py --dry-run --intraday
python main.py --intraday
```

Live **Swing (Delivery)** execution during market hours (09:15–15:30 IST):

```bash
python main.py
```

Launch the local monitoring dashboard (in a second terminal):

```bash
python dashboard.py
# Open http://127.0.0.1:8501 in your browser
```

## Running Unit Tests

```bash
python3 -m unittest discover -s tests -v
```
