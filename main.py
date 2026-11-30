"""Session management, market-hours enforcement, and main trading loop."""

from __future__ import annotations

import argparse
import importlib.util
import logging
import sys
import time
from collections import defaultdict, deque
from datetime import datetime, time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo

# Ensure Python's stdlib `selectors` is cached before Playwright/asyncio imports it,
# so our local `selectors.py` never shadows the standard library module.
if "selectors" not in sys.modules:
    _script_dir = str(Path(__file__).resolve().parent)
    _orig_path = sys.path[:]
    try:
        sys.path = [p for p in sys.path if p != _script_dir]
        import selectors as _stdlib_selectors  # noqa: F401
    finally:
        sys.path = _orig_path

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError, sync_playwright

from audit_log import record_finding, record_latest_quote, setup_logging
from executor import OrderExecutor
from state import (
    DailyBuyShareCapExceededError,
    DailyTradeCapExceededError,
    PositionStore,
    TradeStateStore,
)
from strategy import SignalAction, StrategyConfig, WatchlistQuote, WatchlistStrategy


def _load_local_selectors():
    path = Path(__file__).resolve().with_name("selectors.py")
    spec = importlib.util.spec_from_file_location("groww_selectors", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load local selectors module from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_local_selectors = _load_local_selectors()
GROWW_DASHBOARD_URL = _local_selectors.GROWW_DASHBOARD_URL
GrowwLocators = _local_selectors.GrowwLocators

IST = ZoneInfo("Asia/Kolkata")
MARKET_OPEN_IST = dt_time(9, 15)
MARKET_CLOSE_IST = dt_time(15, 30)

logger = logging.getLogger("groww_assistant")


def is_within_market_hours(now: datetime | None = None) -> bool:
    """Return True if current IST time is Mon-Fri between 09:15 and 15:30 inclusive."""
    current = now.astimezone(IST) if now is not None else datetime.now(IST)
    if current.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    current_time = current.time().replace(tzinfo=None)
    return MARKET_OPEN_IST <= current_time <= MARKET_CLOSE_IST


def is_session_active(page: Page, timeout_ms: int = 4_000) -> bool:
    """Detect whether the Groww dashboard session is currently authenticated."""
    current_url = (page.url or "").lower()
    if "/login" in current_url or "/signin" in current_url:
        return False

    try:
        if GrowwLocators.login_button(page).is_visible(timeout=1_500):
            return False
    except PlaywrightTimeoutError:
        pass

    try:
        return GrowwLocators.logged_in_indicator(page).is_visible(timeout=timeout_ms)
    except PlaywrightTimeoutError:
        return False


def ensure_authenticated_session(page: Page) -> None:
    """Navigate to Groww and pause for manual login/2FA/PIN if logged out."""
    logger.info("Navigating to Groww dashboard: %s", GROWW_DASHBOARD_URL)
    page.goto(GROWW_DASHBOARD_URL, wait_until="domcontentloaded")

    while not is_session_active(page):
        logger.warning(
            "Groww session is not active (url=%s). Complete login and 2FA/PIN in the "
            "opened Chromium window.",
            page.url,
        )
        input("Press Enter here once you are logged into the Groww dashboard...")
        page.wait_for_load_state("domcontentloaded")

    logger.info("Authenticated Groww session detected.")


DEFAULT_WATCHLIST = "ITC,SBIN,HDFCBANK,WIPRO,RELIANCE"
DEFAULT_MAX_BUDGET_INR = 2500.0


def load_watchlist_symbols(watchlist_arg: str, watchlist_file: str | None) -> list[str]:
    """Parse symbols from --watchlist and/or a --watchlist-file (preserving order)."""
    raw_items: list[str] = []

    if watchlist_file:
        content = Path(watchlist_file).read_text(encoding="utf-8")
        for line in content.splitlines():
            stripped = line.split("#", 1)[0].strip()
            if stripped:
                raw_items.extend(part.strip() for part in stripped.split(","))
    else:
        raw_items.extend(part.strip() for part in watchlist_arg.split(","))

    seen: set[str] = set()
    symbols: list[str] = []
    for item in raw_items:
        sym = item.upper()
        if sym and sym not in seen:
            seen.add(sym)
            symbols.append(sym)
    return symbols


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Modular Playwright trading assistant for Groww Web."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate the full flow and log intended actions without clicking submit.",
    )
    parser.add_argument(
        "--watchlist",
        default=DEFAULT_WATCHLIST,
        help="Comma-separated list of stock symbols to monitor.",
    )
    parser.add_argument(
        "--watchlist-file",
        default=None,
        help="Optional path to a text file with stock symbols (one per line or comma-separated).",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=60.0,
        help="Seconds to wait between watchlist monitoring cycles (default: 60s).",
    )
    parser.add_argument(
        "--hold-days",
        type=int,
        default=5,
        help="Max holding period in calendar days before exiting flat positions (e.g. 5 or 6).",
    )
    parser.add_argument(
        "--take-profit-pct",
        type=float,
        default=None,
        help="Take-profit fraction (default: 0.015 for --intraday, 0.06 for swing).",
    )
    parser.add_argument(
        "--stop-loss-pct",
        type=float,
        default=None,
        help="Initial stop-loss fraction (default: 0.01 for --intraday, 0.03 for swing).",
    )
    parser.add_argument(
        "--intraday",
        action="store_true",
        help="Dedicate this run to Intraday (MIS) trades: +1.5%% TP, -1%% SL, 14:45 cutoff, 15:10 square-off.",
    )
    parser.add_argument(
        "--budget",
        type=float,
        default=DEFAULT_MAX_BUDGET_INR,
        help="Maximum total INR capital allowed across open positions (default: 2500).",
    )
    parser.add_argument(
        "--positions-file",
        default="positions_state.json",
        help="JSON file storing open multi-day swing positions.",
    )
    parser.add_argument(
        "--profile-dir",
        default="./browser_profile",
        help="Directory for Chromium persistent context (stores login/cookies).",
    )
    parser.add_argument(
        "--state-file",
        default="trade_state.json",
        help="JSON file storing daily executed order counts.",
    )
    parser.add_argument(
        "--screenshot-dir",
        default="./logs/screenshots",
        help="Directory for post-order audit screenshots.",
    )
    parser.add_argument(
        "--ignore-market-hours",
        action="store_true",
        help="Allow running outside 09:15-15:30 IST (intended for dry-run testing).",
    )
    parser.add_argument(
        "--browser-channel",
        default=None,
        help="Optional Playwright browser channel (e.g. 'chrome' to use system Chrome).",
    )
    parser.add_argument(
        "--max-cycles",
        type=int,
        default=None,
        help="Optional max monitoring cycles before exiting (useful for bounded dry runs).",
    )
    return parser.parse_args(argv)


def run_monitoring_loop(
    page: Page,
    symbols: list[str],
    state_store: TradeStateStore,
    position_store: PositionStore,
    strategy: WatchlistStrategy,
    executor: OrderExecutor,
    poll_interval: float,
    ignore_market_hours: bool,
    max_budget: float = DEFAULT_MAX_BUDGET_INR,
    max_cycles: int | None = None,
) -> None:
    """Poll watchlist symbols during market hours and execute qualifying signals."""
    price_history: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=60))
    outlier_streak: dict[str, list[float]] = defaultdict(list)
    cycles_completed = 0

    logger.info(
        "Starting monitoring loop | mode=%s | symbols=%s | dry_run=%s | daily_trades=%d/%d",
        strategy.config.product,
        symbols,
        executor.dry_run,
        state_store.get_trade_count(),
        state_store.daily_cap,
    )

    while True:
        if not ignore_market_hours and not is_within_market_hours():
            now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
            logger.info(
                "Outside market hours (09:15-15:30 IST). Current time: %s. Exiting loop.",
                now_ist,
            )
            break

        if not state_store.can_place_trade():
            logger.warning(
                "Daily trade cap reached (%d/%d). Stopping new order execution.",
                state_store.get_trade_count(),
                state_store.daily_cap,
            )
            break

        for symbol in symbols:
            if not state_store.can_place_trade():
                break

            open_position = position_store.get_position(symbol)
            if (
                open_position is not None
                and open_position.product.lower() != strategy.config.product.lower()
            ):
                logger.debug(
                    "Skipping %s (held as %s, current run mode is %s).",
                    symbol,
                    open_position.product,
                    strategy.config.product,
                )
                continue

            if open_position is None and not state_store.can_place_daily_buy():
                logger.debug(
                    "Skipping flat symbol %s (daily 1-share BUY cap already reached).",
                    symbol,
                )
                continue

            price = executor.fetch_symbol_price(symbol)
            if price is None:
                continue

            history = price_history[symbol]
            quote = WatchlistQuote(
                symbol=symbol,
                last_price=price,
                recent_prices=tuple(history),
            )

            if open_position is not None:
                # Only update peak price with non-outlier quotes
                if not history or abs(price - (sum(history) / len(history))) / (sum(history) / len(history)) <= 0.20:
                    open_position = position_store.update_highest_price(symbol, price)

            signal = strategy.evaluate(
                quote,
                open_position=open_position,
                current_date=state_store.current_ist_date(),
                current_time_ist=datetime.now(IST).time().replace(tzinfo=None),
            )

            is_outlier = "outlier quote" in signal.reason.lower()
            if is_outlier:
                # If the initial sample was poisoned, two consistent quotes reset the history
                streak = outlier_streak[symbol]
                streak.append(price)
                if (
                    len(history) <= 2
                    and len(streak) >= 2
                    and abs(streak[-1] - streak[-2]) / max(streak[-2], 1e-9) <= 0.05
                ):
                    history.clear()
                    history.extend(streak[-2:])
                    streak.clear()
                    logger.info(
                        "Reset stale initial price history for %s using consistent quotes.",
                        symbol,
                    )
            else:
                outlier_streak[symbol].clear()
                history.append(price)

            logger.info(
                "Signal [%s]: %s | price=₹%.2f | %s",
                symbol,
                signal.action.value,
                price,
                signal.reason,
            )
            record_latest_quote(
                symbol=symbol,
                price=price,
                action=signal.action.value,
                reason=signal.reason,
            )

            if is_outlier:
                record_finding(
                    "OUTLIER_QUOTE",
                    {"symbol": symbol, "price": price, "reason": signal.reason},
                )
            elif signal.action != SignalAction.HOLD:
                record_finding(
                    "SIGNAL",
                    {
                        "symbol": symbol,
                        "action": signal.action.value,
                        "price": price,
                        "quantity": signal.quantity,
                        "stop_loss": signal.stop_loss,
                        "reason": signal.reason,
                    },
                )

            if signal.action != SignalAction.HOLD:
                if (
                    signal.action == SignalAction.BUY
                    and not position_store.can_afford(price * signal.quantity, max_budget)
                ):
                    remaining = position_store.remaining_budget(max_budget)
                    logger.warning(
                        "Skipping BUY [%s]: price ₹%.2f exceeds remaining budget ₹%.2f (cap ₹%.2f).",
                        symbol,
                        price * signal.quantity,
                        remaining,
                        max_budget,
                    )
                    record_finding(
                        "BUDGET_SKIP",
                        {
                            "symbol": symbol,
                            "price": price,
                            "remaining_budget": remaining,
                            "max_budget": max_budget,
                        },
                    )
                    continue

                try:
                    executor.execute_signal(signal)
                except DailyBuyShareCapExceededError as exc:
                    logger.warning("%s", exc)
                    continue
                except DailyTradeCapExceededError as exc:
                    logger.warning("%s", exc)
                    break

        cycles_completed += 1
        if max_cycles is not None and cycles_completed >= max_cycles:
            logger.info("Reached max_cycles=%d. Exiting monitoring loop.", max_cycles)
            break

        time.sleep(poll_interval)


def build_strategy_config(args: argparse.Namespace) -> StrategyConfig:
    """Resolve StrategyConfig defaults for dedicated --intraday vs Delivery swing runs."""
    if getattr(args, "intraday", False):
        return StrategyConfig(
            product="Intraday",
            hold_days=0,
            min_history_points=10,
            take_profit_pct=args.take_profit_pct if args.take_profit_pct is not None else 0.015,
            stop_loss_pct=args.stop_loss_pct if args.stop_loss_pct is not None else 0.01,
            trailing_activation_pct=0.008,
            trailing_stop_pct=0.005,
        )
    return StrategyConfig(
        product="Delivery",
        hold_days=args.hold_days,
        min_history_points=5,
        take_profit_pct=args.take_profit_pct if args.take_profit_pct is not None else 0.06,
        stop_loss_pct=args.stop_loss_pct if args.stop_loss_pct is not None else 0.03,
    )


def main(argv: list[str] | None = None) -> int:
    setup_logging("logs")
    args = parse_args(argv)
    symbols = load_watchlist_symbols(args.watchlist, args.watchlist_file)
    if not symbols:
        logger.error("Watchlist cannot be empty.")
        return 1

    profile_dir = Path(args.profile_dir).resolve()
    profile_dir.mkdir(parents=True, exist_ok=True)

    state_store = TradeStateStore(state_file=args.state_file)
    if not state_store.can_place_trade():
        logger.warning(
            "Persisted daily cap already reached (%d/%d) for %s. Exiting.",
            state_store.get_trade_count(),
            state_store.daily_cap,
            state_store.current_ist_date(),
        )
        return 0

    if not args.ignore_market_hours and not is_within_market_hours():
        now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        logger.info(
            "Market is closed (%s). Trading hours are 09:15-15:30 IST Mon-Fri.",
            now_ist,
        )
        return 0

    position_store = PositionStore(positions_file=args.positions_file)
    strategy = WatchlistStrategy(build_strategy_config(args))

    with sync_playwright() as p:
        launch_kwargs: dict[str, object] = {
            "user_data_dir": str(profile_dir),
            "headless": False,
            "viewport": {"width": 1440, "height": 900},
        }
        if args.browser_channel:
            launch_kwargs["channel"] = args.browser_channel
        context = p.chromium.launch_persistent_context(**launch_kwargs)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            ensure_authenticated_session(page)
            executor = OrderExecutor(
                page=page,
                state_store=state_store,
                position_store=position_store,
                screenshot_dir=args.screenshot_dir,
                dry_run=args.dry_run,
            )
            run_monitoring_loop(
                page=page,
                symbols=symbols,
                state_store=state_store,
                position_store=position_store,
                strategy=strategy,
                executor=executor,
                poll_interval=args.poll_interval,
                ignore_market_hours=args.ignore_market_hours,
                max_budget=args.budget,
                max_cycles=args.max_cycles,
            )
        except KeyboardInterrupt:
            logger.info("Interrupted by user. Shutting down cleanly.")
        finally:
            try:
                context.close()
            except Exception:
                pass

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
