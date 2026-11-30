# AGENTS.md

Guidance for coding agents working in `groww_trading_assistant`.

## Project Overview

Modular Playwright (`sync_api`) trading assistant for Groww Web (`https://groww.in`), built for cautious automated trading with an INR 2,500 starter budget, persistent Chromium login (`./browser_profile`), hard daily safety caps, and a local monitoring dashboard.

### Module Map
- `main.py` — CLI entrypoint, session check (`ensure_authenticated_session`), IST market hours (`09:15–15:30` Mon–Fri), budget check, and monitoring loop.
- `state.py` — Atomic JSON persistence (`trade_state.json` for daily caps: max `3` orders/day and max `1` `BUY` share/day; `positions_state.json` for open swing positions & budget tracking).
- `strategy.py` — Decoupled `WatchlistStrategy` supporting Delivery swing (`+6%` TP, `-3%` SL, `5`-day max hold, `5`-sample baseline) and dedicated `--intraday` mode (`+1.5%` TP, `-1%` SL, `10`-sample baseline, `14:45 IST` entry cutoff, `15:10 IST` square-off); requires bounce + non-downtrend confirmation and ignores `>20%` outlier spikes.
- `selectors.py` — Isolated semantic Playwright locators (`GrowwLocators`).
- `executor.py` — Human-paced Playwright interactions (`OrderExecutor`), recent-search shortcut, `Price Market` / `Price Limit` handling, order confirmation checks, and `./logs/screenshots/` capture.
- `audit_log.py` — Configures `./logs/trading_assistant.log`, appends JSONL events to `./logs/findings.jsonl`, and writes `./logs/quotes.json`.
- `dashboard.py` — Zero-dependency local HTTP dashboard on `127.0.0.1:8501` combining live quotes, holdings/P&L, dry-run findings, screenshots, and logs.
- `watchlist.txt` — Default watchlist (`ITC`, `SBIN`, `HDFCBANK`, `WIPRO`, `RELIANCE`).
- `launch.sh` — Interactive launcher script (referenced by Desktop `.desktop` shortcut).
- `tests/test_trading_assistant.py` — Unit tests (`unittest` with mocked Playwright).

## Critical Rules & Gotchas

1. **`selectors.py` shadows Python's stdlib `selectors`**
   - Because `selectors.py` lives at the repo root, running `python -m <module>` from inside this directory prepends `""` to `sys.path` and breaks stdlib modules (`subprocess`, `asyncio`, `socketserver`, `unittest.mock`).
   - Always pass `-P` when invoking module commands from inside the repo:
     ```bash
     python3 -P -m venv .venv
     python3 -P -m unittest discover -s tests -v
     ```
   - Entrypoint scripts that import `playwright` or `http.server` (`main.py`, `dashboard.py`) must cache stdlib `selectors` in `sys.modules` before importing those libraries.

2. **Playwright Locator Rules (`selectors.py`)**
   - Strictly use semantic Playwright locators (`get_by_role`, `get_by_text`, `get_by_placeholder`, `get_by_test_id`, `get_by_label`). Do not introduce fragile generated CSS class selectors.
   - Never put an unescaped `/` inside `re.compile(...)` passed to `get_by_role(..., name=...)`—Playwright's role selector parser treats `/` as a regex delimiter and throws `InvalidSelectorError`.

3. **Safety & Financial Guardrails (Do Not Weaken)**
   - Keep `DEFAULT_DAILY_TRADE_CAP = 3` and `DEFAULT_DAILY_BUY_SHARE_CAP = 1` enforced across restarts in `state.py`.
   - When `daily_buy_shares` is exhausted, skip flat symbols (`continue`) rather than breaking out of the symbol loop so open positions are still monitored for `SELL` exits.
   - Keep `--dry-run` strictly non-destructive: never click the final submit button or write to `trade_state.json` / `positions_state.json`.
   - Keep `browser_profile/`, `.venv/`, `logs/`, `trade_state.json`, and `positions_state.json` in `.gitignore`—never commit session cookies or runtime state.

4. **Testing & Verification**
   - Unit tests must mock `playwright.sync_api`, `time.sleep`, `main.record_latest_quote`, and `main.record_finding` so running tests never pollutes `./logs/` or state files.
   - After any Python change, verify before finishing:
     ```bash
     python3 -m py_compile *.py
     python3 -P -m unittest discover -s tests -v
     ```
