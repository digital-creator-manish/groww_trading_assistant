"""Beginner-friendly local web dashboard for dry runs, live runs, prices, and logs."""

from __future__ import annotations

import argparse
import html
import json
import sys
from datetime import datetime, time as dt_time
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from zoneinfo import ZoneInfo

# Ensure stdlib `selectors` is cached before `http.server`/`socketserver` imports it,
# so local `selectors.py` never shadows the standard library module.
if "selectors" not in sys.modules:
    _script_dir = str(Path(__file__).resolve().parent)
    _orig_path = sys.path[:]
    try:
        sys.path = [p for p in sys.path if p != _script_dir]
        import selectors as _stdlib_selectors  # noqa: F401
    finally:
        sys.path = _orig_path

from http import HTTPStatus  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

from state import (
    DEFAULT_DAILY_BUY_SHARE_CAP,
    DEFAULT_DAILY_TRADE_CAP,
    PositionStore,
    TradeStateStore,
)

IST = ZoneInfo("Asia/Kolkata")
MARKET_OPEN_IST = dt_time(9, 15)
MARKET_CLOSE_IST = dt_time(15, 30)


def is_market_open_now(now: datetime | None = None) -> bool:
    """Return True during NSE hours (Mon-Fri 09:15-15:30 IST)."""
    current = now.astimezone(IST) if now is not None else datetime.now(IST)
    if current.weekday() >= 5:
        return False
    t = current.time().replace(tzinfo=None)
    return MARKET_OPEN_IST <= t <= MARKET_CLOSE_IST


def load_findings(findings_file: Path, limit: int = 200) -> list[dict[str, Any]]:
    """Load newest-first structured events from logs/findings.jsonl."""
    if not findings_file.exists():
        return []
    events: list[dict[str, Any]] = []
    for line in findings_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                events.append(parsed)
        except json.JSONDecodeError:
            continue
    events.reverse()
    return events[:limit]


def load_latest_quotes(quotes_file: Path) -> list[dict[str, Any]]:
    """Load latest fetched stock prices from logs/quotes.json."""
    if not quotes_file.exists():
        return []
    try:
        raw = json.loads(quotes_file.read_text(encoding="utf-8") or "{}")
    except (json.JSONDecodeError, OSError):
        return []
    if not isinstance(raw, dict):
        return []
    return [raw[k] for k in sorted(raw.keys()) if isinstance(raw[k], dict)]


def load_log_tail(log_file: Path, max_lines: int = 120) -> list[str]:
    """Return the last N lines of logs/trading_assistant.log."""
    if not log_file.exists():
        return []
    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    return lines[-max_lines:]


def list_screenshots(screenshot_dir: Path, limit: int = 50) -> list[dict[str, str]]:
    """Return newest-first PNG screenshot metadata from logs/screenshots/."""
    if not screenshot_dir.exists():
        return []
    files = sorted(
        (p for p in screenshot_dir.iterdir() if p.is_file() and p.suffix.lower() == ".png"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    items: list[dict[str, str]] = []
    for p in files[:limit]:
        name_lower = p.name.lower()
        if "dry_run" in name_lower:
            kind = "DRY_RUN"
        elif "confirmed" in name_lower and "unconfirmed" not in name_lower:
            kind = "LIVE_CONFIRMED"
        elif "timeout" in name_lower or "unconfirmed" in name_lower:
            kind = "WARNING"
        else:
            kind = "OTHER"
        items.append({"filename": p.name, "kind": kind, "url": f"/screenshots/{p.name}"})
    return items


def build_dashboard_snapshot(
    base_dir: Path | str = ".",
    max_budget: float = 2500.0,
) -> dict[str, Any]:
    """Aggregate live orders, open positions, watchlist prices, dry-run findings, screenshots, and logs."""
    root = Path(base_dir)
    state_store = TradeStateStore(state_file=root / "trade_state.json")
    position_store = PositionStore(positions_file=root / "positions_state.json")
    today_ist = state_store.current_ist_date()

    # Load all live orders across dates (newest first)
    all_live_orders: list[dict[str, Any]] = []
    state_file = root / "trade_state.json"
    if state_file.exists():
        try:
            raw_state = json.loads(state_file.read_text(encoding="utf-8") or "{}")
            if isinstance(raw_state, dict):
                for date_key, orders in sorted(raw_state.items(), reverse=True):
                    if isinstance(orders, list):
                        for order in reversed(orders):
                            if isinstance(order, dict):
                                all_live_orders.append({"date": date_key, **order})
        except (json.JSONDecodeError, OSError):
            pass

    latest_quotes = load_latest_quotes(root / "logs" / "quotes.json")
    quote_by_symbol = {q.get("symbol"): q for q in latest_quotes if q.get("symbol")}

    open_positions: list[dict[str, Any]] = []
    for pos in position_store.list_positions():
        current_quote = quote_by_symbol.get(pos.symbol, {})
        current_price = current_quote.get("price")
        pnl_rs = None
        pnl_pct = None
        if isinstance(current_price, (int, float)) and pos.entry_price > 0:
            pnl_rs = round((current_price - pos.entry_price) * pos.quantity, 2)
            pnl_pct = round(((current_price - pos.entry_price) / pos.entry_price) * 100, 2)

        target_price = round(pos.entry_price * 1.06, 2) if pos.entry_price > 0 else None
        open_positions.append(
            {
                "symbol": pos.symbol,
                "entry_date": pos.entry_date,
                "entry_price": pos.entry_price,
                "current_price": current_price,
                "pnl_rs": pnl_rs,
                "pnl_pct": pnl_pct,
                "target_price": target_price,
                "highest_price": pos.highest_price,
                "stop_loss": pos.stop_loss,
                "quantity": pos.quantity,
            }
        )

    findings = load_findings(root / "logs" / "findings.jsonl")
    dry_runs = [f for f in findings if f.get("event") == "ORDER_DRY_RUN"]
    screenshots = list_screenshots(root / "logs" / "screenshots")
    log_lines = load_log_tail(root / "logs" / "trading_assistant.log")

    invested_inr = position_store.total_invested()
    remaining_inr = position_store.remaining_budget(max_budget)

    return {
        "generated_at_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
        "today_ist": today_ist,
        "market_open_now": is_market_open_now(),
        "summary": {
            "daily_trades_used": state_store.get_trade_count(today_ist),
            "daily_trades_cap": DEFAULT_DAILY_TRADE_CAP,
            "daily_buy_shares_used": state_store.get_daily_buy_shares(today_ist),
            "daily_buy_shares_cap": DEFAULT_DAILY_BUY_SHARE_CAP,
            "open_positions_count": len(open_positions),
            "invested_inr": invested_inr,
            "remaining_budget_inr": remaining_inr,
            "max_budget_inr": max_budget,
            "live_orders_total": len(all_live_orders),
            "dry_runs_total": len(dry_runs),
        },
        "latest_quotes": latest_quotes,
        "open_positions": open_positions,
        "live_orders": all_live_orders,
        "findings": findings,
        "screenshots": screenshots,
        "log_lines": log_lines,
    }


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Groww Trading Assistant — Simple Dashboard</title>
  <style>
    :root {
      --bg: #0f172a; --card: #1e293b; --border: #334155;
      --text: #f8fafc; --muted: #94a3b8; --green: #22c55e;
      --amber: #f59e0b; --red: #ef4444; --blue: #38bdf8;
    }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); padding: 24px; line-height: 1.5; }
    .container { max-width: 1180px; margin: 0 auto; }
    header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; margin-bottom: 16px; }
    h1 { margin: 0; font-size: 1.45rem; }
    .subtitle { color: var(--muted); font-size: 0.92rem; margin-top: 2px; }
    .meta { color: var(--muted); font-size: 0.88rem; display: flex; align-items: center; gap: 10px; }
    button { background: var(--card); color: var(--text); border: 1px solid var(--border); padding: 8px 14px; border-radius: 8px; cursor: pointer; font-size: 0.86rem; }
    button:hover { border-color: var(--blue); }
    button.active { background: #0ea5e9; border-color: #0ea5e9; color: #0f172a; font-weight: 600; }
    .status-banner { background: #172554; border: 1px solid #1d4ed8; border-radius: 12px; padding: 14px 18px; margin-bottom: 18px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }
    .status-banner strong { font-size: 1rem; }
    .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 14px; margin-bottom: 20px; }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }
    .card .label { color: var(--muted); font-size: 0.82rem; font-weight: 600; }
    .card .value { font-size: 1.7rem; font-weight: 700; margin: 4px 0; }
    .card .hint { color: var(--muted); font-size: 0.78rem; }
    .tabs { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 16px; }
    .panel { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 18px; margin-bottom: 18px; overflow-x: auto; }
    .panel h2 { margin: 0 0 4px; font-size: 1.08rem; }
    .panel .desc { color: var(--muted); font-size: 0.84rem; margin-bottom: 14px; }
    table { width: 100%; border-collapse: collapse; font-size: 0.9rem; }
    th, td { text-align: left; padding: 10px 10px; border-bottom: 1px solid var(--border); }
    th { color: var(--muted); font-weight: 600; font-size: 0.82rem; }
    .badge { display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 0.76rem; font-weight: 600; white-space: nowrap; }
    .badge-green { background: rgba(34,197,94,0.18); color: var(--green); }
    .badge-amber { background: rgba(245,158,11,0.18); color: var(--amber); }
    .badge-red { background: rgba(239,68,68,0.18); color: var(--red); }
    .badge-blue { background: rgba(56,189,248,0.18); color: var(--blue); }
    .badge-gray { background: rgba(148,163,184,0.18); color: var(--muted); }
    .pos { color: var(--green); font-weight: 600; }
    .neg { color: var(--red); font-weight: 600; }
    .gallery { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 12px; }
    .shot { background: #0b1220; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
    .shot img { width: 100%; height: 140px; object-fit: cover; display: block; cursor: pointer; }
    .shot .cap { padding: 8px; font-size: 0.76rem; color: var(--muted); word-break: break-all; }
    details summary { cursor: pointer; font-weight: 600; color: var(--text); }
    pre.logs { background: #0b1220; border: 1px solid var(--border); border-radius: 8px; padding: 12px; max-height: 300px; overflow: auto; font-size: 0.8rem; line-height: 1.45; margin-top: 12px; }
    .empty { color: var(--muted); font-size: 0.9rem; padding: 6px 0; }
    a { color: var(--blue); text-decoration: none; }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div>
        <h1>Groww Trading Assistant</h1>
        <div class="subtitle">Simple view of stock prices, test runs (dry runs), real orders, and screenshots</div>
      </div>
      <div class="meta">
        <span id="updatedAt">Loading...</span>
        <button onclick="refreshData()">Refresh Now</button>
      </div>
    </header>

    <div class="status-banner" id="statusBanner">Loading status...</div>

    <div class="cards" id="summaryCards"></div>

    <div class="tabs">
      <button class="active" onclick="setFilter('ALL', this)">Everything</button>
      <button onclick="setFilter('DRY_RUN', this)">Test Runs (Dry Run)</button>
      <button onclick="setFilter('LIVE', this)">Real Orders &amp; Holdings</button>
      <button onclick="setFilter('ISSUES', this)">Warnings &amp; Glitches</button>
    </div>

    <div class="panel" id="quotesPanel">
      <h2>1. Watchlist Prices</h2>
      <div class="desc">Latest prices checked by the script. It waits for at least 3 samples and a small dip (-0.3%) before buying 1 share.</div>
      <div id="quotesBody"></div>
    </div>

    <div class="panel" id="positionsPanel">
      <h2>2. Stocks You Currently Hold</h2>
      <div class="desc">Your open shares. The assistant sells automatically at +6% profit, if a safety stop-loss hits, or after 5–6 days.</div>
      <div id="positionsBody"></div>
    </div>

    <div class="panel" id="livePanel">
      <h2>3. Real Orders Placed</h2>
      <div class="desc">Confirmed orders sent on Groww (counted toward your daily safety limits).</div>
      <div id="liveBody"></div>
    </div>

    <div class="panel" id="findingsPanel">
      <h2>4. Test Runs (Dry Runs), Buy/Sell Signals &amp; Warnings</h2>
      <div class="desc">Dry runs simulate the full Groww order form without clicking submit — no real money is used.</div>
      <div id="findingsBody"></div>
    </div>

    <div class="panel">
      <h2>5. Proof Screenshots</h2>
      <div class="desc">Click any image to view full size.</div>
      <div id="screenshotsBody" class="gallery"></div>
    </div>

    <div class="panel">
      <details>
        <summary>Show Raw Technical Log (Optional)</summary>
        <pre class="logs" id="logsBody">Loading...</pre>
      </details>
    </div>
  </div>

  <script>
    let currentFilter = 'ALL';
    let latestData = null;

    function esc(v) {
      return String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }

    function setFilter(mode, btn) {
      currentFilter = mode;
      document.querySelectorAll('.tabs button').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      if (latestData) render(latestData);
    }

    function badge(text, cls) {
      return `<span class="badge ${cls}">${esc(text)}</span>`;
    }

    function friendlyActionBadge(action) {
      if (action === 'BUY') return badge('Ready to BUY', 'badge-green');
      if (action === 'SELL') return badge('Ready to SELL', 'badge-red');
      return badge('Waiting (HOLD)', 'badge-gray');
    }

    function friendlyEventBadge(ev) {
      if (ev === 'ORDER_DRY_RUN') return badge('Test Order (Dry Run)', 'badge-amber');
      if (ev === 'SIGNAL') return badge('Buy/Sell Signal', 'badge-blue');
      if (ev === 'PRICE_FETCH_TIMEOUT') return badge('Price Read Timeout', 'badge-red');
      if (ev === 'ORDER_TICKET_TIMEOUT') return badge('Order Form Timeout', 'badge-red');
      if (ev === 'OUTLIER_QUOTE') return badge('Ignored Price Glitch', 'badge-red');
      if (ev === 'BUDGET_SKIP') return badge('Over ₹2,500 Budget', 'badge-amber');
      return badge(ev, 'badge-green');
    }

    function render(data) {
      document.getElementById('updatedAt').textContent = `Auto-refreshes every 10s • ${data.generated_at_ist}`;
      const s = data.summary;

      const marketBadge = data.market_open_now
        ? badge('Market Open (9:15 AM – 3:30 PM IST)', 'badge-green')
        : badge('Market Closed', 'badge-gray');
      const buyLeft = Math.max(0, s.daily_buy_shares_cap - s.daily_buy_shares_used);
      const summaryText = buyLeft > 0
        ? `Ready to buy up to ${buyLeft} share today (${s.daily_trades_used} of ${s.daily_trades_cap} total daily orders used).`
        : `Today's 1-share buy limit is reached. Watching your held stocks for a profitable exit.`;
      document.getElementById('statusBanner').innerHTML = `
        <div><strong>Today (${esc(data.today_ist)}):</strong> ${esc(summaryText)}</div>
        <div>${marketBadge}</div>
      `;

      document.getElementById('summaryCards').innerHTML = `
        <div class="card">
          <div class="label">New Shares Bought Today</div>
          <div class="value">${s.daily_buy_shares_used} / ${s.daily_buy_shares_cap}</div>
          <div class="hint">Safety cap: max 1 new share bought per day</div>
        </div>
        <div class="card">
          <div class="label">Total Real Orders Today</div>
          <div class="value">${s.daily_trades_used} / ${s.daily_trades_cap}</div>
          <div class="hint">Includes both buys and sells (max 3/day)</div>
        </div>
        <div class="card">
          <div class="label">Budget Used</div>
          <div class="value">₹${esc(s.invested_inr)} / ₹${esc(s.max_budget_inr)}</div>
          <div class="hint">₹${esc(s.remaining_budget_inr)} remaining for new buys</div>
        </div>
        <div class="card">
          <div class="label">Stocks Currently Held</div>
          <div class="value">${s.open_positions_count}</div>
          <div class="hint">Auto-sells at +6% profit, stop-loss, or Day 5</div>
        </div>
        <div class="card">
          <div class="label">Dry-Run Test Orders</div>
          <div class="value">${s.dry_runs_total}</div>
          <div class="hint">Practice simulations (no real money spent)</div>
        </div>
      `;

      document.getElementById('quotesPanel').style.display = (currentFilter === 'ALL' || currentFilter === 'DRY_RUN') ? '' : 'none';
      document.getElementById('positionsPanel').style.display = (currentFilter === 'ALL' || currentFilter === 'LIVE') ? '' : 'none';
      document.getElementById('livePanel').style.display = (currentFilter === 'ALL' || currentFilter === 'LIVE') ? '' : 'none';
      document.getElementById('findingsPanel').style.display = (currentFilter !== 'LIVE') ? '' : 'none';

      // 1. Live Watchlist Prices
      const qBody = document.getElementById('quotesBody');
      if (!data.latest_quotes || !data.latest_quotes.length) {
        qBody.innerHTML = '<div class="empty">No prices fetched yet. Start <code>python main.py --dry-run</code> to begin watching your stocks.</div>';
      } else {
        qBody.innerHTML = `<table><thead><tr><th>Stock</th><th>Latest Price</th><th>Status</th><th>What It Is Doing</th><th>Last Checked</th></tr></thead><tbody>` +
          data.latest_quotes.map(q => {
            return `<tr><td><b>${esc(q.symbol)}</b></td><td>₹${esc(q.price)}</td><td>${friendlyActionBadge(q.action)}</td><td>${esc(q.reason)}</td><td style="color:var(--muted);font-size:0.82rem;">${esc(q.updated_at_ist)}</td></tr>`;
          }).join('') +
          `</tbody></table>`;
      }

      // 2. Open positions
      const posBody = document.getElementById('positionsBody');
      if (!data.open_positions.length) {
        posBody.innerHTML = '<div class="empty">You do not hold any open stocks from this assistant yet.</div>';
      } else {
        posBody.innerHTML = `<table><thead><tr><th>Stock</th><th>Bought On</th><th>Buy Price</th><th>Current Price</th><th>Profit / Loss</th><th>Sell Target (+6%)</th><th>Stop Loss</th><th>Qty</th></tr></thead><tbody>` +
          data.open_positions.map(p => {
            let pnlHtml = '-';
            if (p.pnl_rs !== null && p.pnl_pct !== null) {
              const cls = p.pnl_rs >= 0 ? 'pos' : 'neg';
              const sign = p.pnl_rs >= 0 ? '+' : '';
              pnlHtml = `<span class="${cls}">${sign}₹${esc(p.pnl_rs)} (${sign}${esc(p.pnl_pct)}%)</span>`;
            }
            return `<tr><td><b>${esc(p.symbol)}</b></td><td>${esc(p.entry_date)}</td><td>₹${esc(p.entry_price)}</td><td>${p.current_price ? '₹'+esc(p.current_price) : '-'}</td><td>${pnlHtml}</td><td>${p.target_price ? '₹'+esc(p.target_price) : '-'}</td><td>${p.stop_loss ? '₹'+esc(p.stop_loss) : '-'}</td><td>${esc(p.quantity)}</td></tr>`;
          }).join('') +
          `</tbody></table>`;
      }

      // 3. Live orders
      const liveBody = document.getElementById('liveBody');
      if (!data.live_orders.length) {
        liveBody.innerHTML = '<div class="empty">No real orders placed yet. (Dry runs never appear here.)</div>';
      } else {
        liveBody.innerHTML = `<table><thead><tr><th>Time</th><th>Stock</th><th>Action</th><th>Qty</th><th>Type</th><th>Stop Loss</th><th>Status</th><th>Proof</th></tr></thead><tbody>` +
          data.live_orders.map(o => {
            const shotName = o.screenshot_path ? o.screenshot_path.split('/').pop() : '';
            const shotLink = shotName ? `<a href="/screenshots/${encodeURIComponent(shotName)}" target="_blank">View Image</a>` : '-';
            const sideCls = o.action === 'BUY' ? 'badge-green' : 'badge-red';
            return `<tr><td style="font-size:0.82rem;">${esc(o.timestamp_ist)}</td><td><b>${esc(o.symbol)}</b></td><td>${badge(o.action, sideCls)}</td><td>${esc(o.quantity)}</td><td>${esc(o.order_type)}</td><td>${o.stop_loss ? '₹'+esc(o.stop_loss) : '-'}</td><td>${badge('Confirmed', 'badge-green')}</td><td>${shotLink}</td></tr>`;
          }).join('') +
          `</tbody></table>`;
      }

      // 4. Findings & dry runs
      let filteredFindings = data.findings;
      if (currentFilter === 'DRY_RUN') filteredFindings = data.findings.filter(f => f.event === 'ORDER_DRY_RUN' || f.event === 'SIGNAL');
      if (currentFilter === 'ISSUES') filteredFindings = data.findings.filter(f => f.event.includes('TIMEOUT') || f.event === 'OUTLIER_QUOTE');

      const findingsBody = document.getElementById('findingsBody');
      if (!filteredFindings.length) {
        findingsBody.innerHTML = '<div class="empty">No events in this category yet.</div>';
      } else {
        findingsBody.innerHTML = `<table><thead><tr><th>Time</th><th>Type</th><th>Stock</th><th>Summary</th><th>Proof</th></tr></thead><tbody>` +
          filteredFindings.map(f => {
            const shotName = f.screenshot ? f.screenshot.split('/').pop() : '';
            const shotLink = shotName ? `<a href="/screenshots/${encodeURIComponent(shotName)}" target="_blank">View Image</a>` : '-';
            const summaryParts = [];
            if (f.action) summaryParts.push(`Action: ${f.action}`);
            if (f.price) summaryParts.push(`Price: ₹${f.price}`);
            if (f.quantity) summaryParts.push(`Qty: ${f.quantity}`);
            if (f.stop_loss) summaryParts.push(`Stop-loss: ₹${f.stop_loss}`);
            if (f.reason) summaryParts.push(f.reason);
            if (f.step) summaryParts.push(`Stopped at: ${f.step}`);
            return `<tr><td style="font-size:0.82rem;">${esc(f.timestamp_ist)}</td><td>${friendlyEventBadge(f.event)}</td><td><b>${esc(f.symbol || '-')}</b></td><td>${esc(summaryParts.join(' • '))}</td><td>${shotLink}</td></tr>`;
          }).join('') +
          `</tbody></table>`;
      }

      // 5. Screenshots
      const shotsBody = document.getElementById('screenshotsBody');
      let shots = data.screenshots;
      if (currentFilter === 'DRY_RUN') shots = shots.filter(x => x.kind === 'DRY_RUN');
      if (currentFilter === 'LIVE') shots = shots.filter(x => x.kind === 'LIVE_CONFIRMED');
      if (currentFilter === 'ISSUES') shots = shots.filter(x => x.kind === 'WARNING');

      if (!shots.length) {
        shotsBody.innerHTML = '<div class="empty">No screenshots saved yet.</div>';
      } else {
        shotsBody.innerHTML = shots.map(s => {
          const label = s.kind === 'DRY_RUN' ? 'Test Run Screenshot'
            : s.kind === 'LIVE_CONFIRMED' ? 'Real Order Screenshot'
            : 'Warning Screenshot';
          return `
            <div class="shot">
              <a href="${esc(s.url)}" target="_blank"><img src="${esc(s.url)}" alt="${esc(s.filename)}" /></a>
              <div class="cap"><b>${esc(label)}</b><br/>${esc(s.filename)}</div>
            </div>
          `;
        }).join('');
      }

      // 6. Logs
      const logsEl = document.getElementById('logsBody');
      logsEl.textContent = data.log_lines.length ? data.log_lines.join('\\n') : 'No log entries yet.';
    }

    async function refreshData() {
      const resp = await fetch('/api/status');
      latestData = await resp.json();
      render(latestData);
    }

    refreshData();
    setInterval(refreshData, 10000);
  </script>
</body>
</html>
"""


def make_handler(base_dir: Path) -> type[BaseHTTPRequestHandler]:
    """Create a request handler bound to base_dir."""
    screenshot_dir = (base_dir / "logs" / "screenshots").resolve()

    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_bytes(self, status: int, content_type: str, payload: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/" or path == "/index.html":
                self._send_bytes(
                    HTTPStatus.OK,
                    "text/html; charset=utf-8",
                    DASHBOARD_HTML.encode("utf-8"),
                )
                return

            if path == "/api/status":
                snapshot = build_dashboard_snapshot(base_dir)
                self._send_bytes(
                    HTTPStatus.OK,
                    "application/json; charset=utf-8",
                    json.dumps(snapshot).encode("utf-8"),
                )
                return

            if path.startswith("/screenshots/"):
                raw_name = unquote(path[len("/screenshots/") :])
                safe_name = Path(raw_name).name
                if (
                    not safe_name
                    or safe_name != raw_name
                    or Path(safe_name).suffix.lower() != ".png"
                ):
                    self._send_bytes(HTTPStatus.BAD_REQUEST, "text/plain", b"Invalid filename")
                    return
                target = (screenshot_dir / safe_name).resolve()
                if target.parent != screenshot_dir or not target.is_file():
                    self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")
                    return
                self._send_bytes(HTTPStatus.OK, "image/png", target.read_bytes())
                return

            self._send_bytes(
                HTTPStatus.NOT_FOUND,
                "text/plain; charset=utf-8",
                html.escape(f"Not found: {path}").encode("utf-8"),
            )

    return DashboardHandler


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Local web dashboard for Groww Trading Assistant dry runs and live runs."
    )
    parser.add_argument("--port", type=int, default=8501, help="Local port (default: 8501).")
    parser.add_argument(
        "--data-dir",
        default=".",
        help="Project directory containing trade_state.json, positions_state.json, and logs/.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    base_dir = Path(args.data_dir).resolve()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(base_dir))
    print(f"Dashboard running at http://127.0.0.1:{args.port} (Press Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
