"""Playwright UI order executor with human-like pacing and screenshot auditing."""

from __future__ import annotations

import importlib.util
import logging
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import Locator, Page, TimeoutError as PlaywrightTimeoutError

from audit_log import record_finding
from state import ExecutedOrderRecord, OpenPosition, PositionStore, TradeStateStore
from strategy import OrderType, SignalAction, TradeSignal


def _load_local_selectors():
    path = Path(__file__).resolve().with_name("selectors.py")
    spec = importlib.util.spec_from_file_location("groww_selectors", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load local selectors module from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GrowwLocators = _load_local_selectors().GrowwLocators

IST = ZoneInfo("Asia/Kolkata")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExecutionResult:
    """Outcome of executing (or simulating) a TradeSignal."""

    executed: bool
    status: str
    message: str
    screenshot_path: Path | None = None


class OrderExecutor:
    """Interacts with the Groww order ticket using randomized human-like delays."""

    def __init__(
        self,
        page: Page,
        state_store: TradeStateStore,
        position_store: PositionStore | None = None,
        screenshot_dir: str | Path = "logs/screenshots",
        dry_run: bool = False,
        min_delay_s: float = 0.4,
        max_delay_s: float = 1.2,
    ) -> None:
        self.page = page
        self.state_store = state_store
        self.position_store = position_store
        self.screenshot_dir = Path(screenshot_dir)
        self.dry_run = dry_run
        self.min_delay_s = min_delay_s
        self.max_delay_s = max_delay_s

    def _human_pause(self, scale: float = 1.0) -> None:
        delay = random.uniform(self.min_delay_s, self.max_delay_s) * scale
        time.sleep(delay)

    def _human_click(self, locator: Locator) -> None:
        locator.wait_for(state="visible", timeout=10_000)
        self._human_pause(0.6)
        locator.click()
        self._human_pause(0.8)

    def _human_type(self, locator: Locator, text: str) -> None:
        locator.wait_for(state="visible", timeout=10_000)
        self._human_pause(0.5)
        locator.click()
        locator.press("Control+a")
        locator.press("Backspace")
        self._human_pause(0.3)
        locator.press_sequentially(text, delay=random.randint(60, 140))
        self._human_pause(0.6)

    def capture_screenshot(self, symbol: str, action: str, tag: str) -> Path:
        """Save a timestamped screenshot to ./logs/screenshots/."""
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(IST).strftime("%Y%m%d_%H%M%S_%f")
        safe_symbol = re.sub(r"[^A-Za-z0-9_-]", "_", symbol.upper())
        filename = f"{timestamp}_{safe_symbol}_{action.upper()}_{tag.lower()}.png"
        path = self.screenshot_dir / filename
        self.page.screenshot(path=str(path), full_page=False)
        logger.info("Saved audit screenshot: %s", path)
        return path

    @staticmethod
    def parse_rupee_price(raw_text: str) -> float | None:
        """Extract a numeric price from formatted Rupee text like '₹2,450.75'."""
        match = re.search(r"₹?\s*([\d,]+(?:\.\d{1,2})?)", raw_text)
        if not match:
            return None
        return float(match.group(1).replace(",", ""))

    def fetch_symbol_price(self, symbol: str) -> float | None:
        """Search for a symbol on Groww and read its visible current price."""
        step = "search_trigger"
        try:
            search_box = GrowwLocators.search_input(self.page)
            if not search_box.is_visible(timeout=1_000):
                self._human_click(GrowwLocators.search_trigger(self.page))

            previous_url = self.page.url
            recent_item = GrowwLocators.recent_search_item(self.page, symbol)
            if recent_item.is_visible(timeout=900):
                step = "recent_search_item"
                self._human_click(recent_item)
            else:
                step = "search_input"
                self._human_type(search_box, symbol)

                step = "search_result_item"
                result_item = GrowwLocators.search_result_item(self.page, symbol)
                self._human_click(result_item)

            # Wait for route change and symbol confirmation so we don't read a stale price
            if self.page.url == previous_url:
                try:
                    self.page.wait_for_url(lambda url: url != previous_url, timeout=4_000)
                except PlaywrightTimeoutError:
                    pass
            self.page.wait_for_load_state("domcontentloaded")

            step = "confirm_symbol_page"
            GrowwLocators.symbol_on_stock_page(self.page, symbol).wait_for(
                state="visible", timeout=5_000
            )
            self._human_pause(0.4)

            step = "current_price_text"
            price_locator = GrowwLocators.current_price_text(self.page)
            price_locator.wait_for(state="visible", timeout=10_000)
            raw_price = price_locator.inner_text()
            return self.parse_rupee_price(raw_price)
        except PlaywrightTimeoutError:
            logger.warning(
                "Timed out fetching price for %s at step=%s (url=%s)",
                symbol,
                step,
                self.page.url,
            )
            record_finding(
                "PRICE_FETCH_TIMEOUT",
                {"symbol": symbol, "step": step, "url": self.page.url},
            )
            return None

    def _populate_order_ticket(self, signal: TradeSignal) -> None:
        """Fill side, order type, quantity, limit price, and optional stop-loss."""
        if signal.action == SignalAction.BUY:
            self._human_click(GrowwLocators.buy_tab(self.page))
        elif signal.action == SignalAction.SELL:
            self._human_click(GrowwLocators.sell_tab(self.page))

        if signal.product.lower() == "intraday":
            self._human_click(GrowwLocators.intraday_tab(self.page))
        else:
            delivery = GrowwLocators.delivery_tab(self.page)
            try:
                if delivery.is_visible(timeout=1_500):
                    self._human_click(delivery)
            except PlaywrightTimeoutError:
                pass

        if signal.order_type == OrderType.MARKET:
            at_market = GrowwLocators.market_price_active_indicator(self.page)
            market_btn = GrowwLocators.order_type_market_button(self.page)
            limit_toggle = GrowwLocators.price_limit_toggle(self.page)
            try:
                if at_market.is_visible(timeout=1_000):
                    pass
                elif market_btn.is_visible(timeout=1_000):
                    self._human_click(market_btn)
                elif limit_toggle.is_visible(timeout=1_500):
                    # Groww displays 'Price Limit' when Limit/AMO is active; click to switch to Market
                    self._human_click(limit_toggle)
                    if market_btn.is_visible(timeout=1_500):
                        self._human_click(market_btn)
                    elif not at_market.is_visible(timeout=1_000):
                        # Market orders unavailable (e.g., after-hours AMO): use current price as Limit
                        fallback_price = signal.limit_price or signal.entry_price
                        if fallback_price is not None:
                            logger.info(
                                "Market option unavailable on ticket; using Limit ₹%.2f",
                                fallback_price,
                            )
                            self._human_type(
                                GrowwLocators.limit_price_input(self.page),
                                f"{fallback_price:.2f}",
                            )
            except PlaywrightTimeoutError:
                logger.debug("Order type toggle not needed or already set.")
        else:
            self._human_click(GrowwLocators.order_type_limit_button(self.page))
            if signal.limit_price is not None:
                self._human_type(
                    GrowwLocators.limit_price_input(self.page),
                    f"{signal.limit_price:.2f}",
                )

        self._human_type(GrowwLocators.quantity_input(self.page), str(signal.quantity))

        if signal.stop_loss is not None:
            sl_toggle = GrowwLocators.stop_loss_toggle(self.page)
            try:
                if sl_toggle.is_visible(timeout=1_500):
                    if not sl_toggle.is_checked():
                        self._human_click(sl_toggle)
                    self._human_type(
                        GrowwLocators.stop_loss_input(self.page),
                        f"{signal.stop_loss:.2f}",
                    )
            except PlaywrightTimeoutError:
                logger.debug("Stop-loss toggle not present on current ticket view.")

    def _verify_order_confirmation(self) -> tuple[bool, str]:
        """Check screen for confirmation or error banners after submitting."""
        confirmation = GrowwLocators.order_confirmation_banner(self.page)
        error_banner = GrowwLocators.order_error_banner(self.page)

        try:
            confirmation.wait_for(state="visible", timeout=8_000)
            return True, confirmation.inner_text().strip()
        except PlaywrightTimeoutError:
            pass

        try:
            if error_banner.is_visible(timeout=2_000):
                return False, error_banner.inner_text().strip()
        except PlaywrightTimeoutError:
            pass

        return False, "Order confirmation banner not detected within timeout."

    def execute_signal(self, signal: TradeSignal) -> ExecutionResult:
        """Execute or dry-run a TradeSignal, enforcing the daily cap and auditing."""
        if signal.action == SignalAction.HOLD:
            return ExecutionResult(
                executed=False,
                status="HOLD",
                message=f"HOLD for {signal.symbol}: {signal.reason}",
            )

        self.state_store.assert_can_place_trade()
        if signal.action == SignalAction.BUY:
            self.state_store.assert_can_place_daily_buy(signal.quantity)

        logger.info(
            "Preparing %s order | symbol=%s qty=%d type=%s sl=%s | dry_run=%s | reason=%s",
            signal.action.value,
            signal.symbol,
            signal.quantity,
            signal.order_type.value,
            signal.stop_loss,
            self.dry_run,
            signal.reason,
        )

        try:
            self._populate_order_ticket(signal)
        except PlaywrightTimeoutError as exc:
            screenshot_path = self.capture_screenshot(
                signal.symbol, signal.action.value, "ticket_timeout"
            )
            msg = f"Timed out populating order ticket for {signal.symbol} (url={self.page.url}): {exc}"
            logger.warning(msg)
            record_finding(
                "ORDER_TICKET_TIMEOUT",
                {
                    "symbol": signal.symbol,
                    "action": signal.action.value,
                    "url": self.page.url,
                    "screenshot": str(screenshot_path),
                },
            )
            return ExecutionResult(
                executed=False,
                status="FAILED",
                message=msg,
                screenshot_path=screenshot_path,
            )

        if self.dry_run:
            screenshot_path = self.capture_screenshot(
                signal.symbol, signal.action.value, "dry_run"
            )
            msg = (
                f"[DRY-RUN] Simulated {signal.action.value} {signal.quantity} "
                f"{signal.symbol} ({signal.order_type.value}, SL={signal.stop_loss}) "
                "without clicking final submit."
            )
            logger.info(msg)
            record_finding(
                "ORDER_DRY_RUN",
                {
                    "symbol": signal.symbol,
                    "action": signal.action.value,
                    "quantity": signal.quantity,
                    "order_type": signal.order_type.value,
                    "stop_loss": signal.stop_loss,
                    "screenshot": str(screenshot_path),
                },
            )
            return ExecutionResult(
                executed=False,
                status="DRY_RUN",
                message=msg,
                screenshot_path=screenshot_path,
            )

        submit_btn = GrowwLocators.submit_order_button(self.page, signal.action.value)
        self._human_click(submit_btn)

        confirmed, status_text = self._verify_order_confirmation()
        tag = "confirmed" if confirmed else "unconfirmed"
        screenshot_path = self.capture_screenshot(signal.symbol, signal.action.value, tag)

        if not confirmed:
            logger.error("Order not confirmed for %s: %s", signal.symbol, status_text)
            return ExecutionResult(
                executed=False,
                status="FAILED",
                message=status_text,
                screenshot_path=screenshot_path,
            )

        record = ExecutedOrderRecord(
            timestamp_ist=datetime.now(IST).isoformat(),
            symbol=signal.symbol,
            action=signal.action.value,
            quantity=signal.quantity,
            order_type=signal.order_type.value,
            stop_loss=signal.stop_loss,
            limit_price=signal.limit_price,
            status="CONFIRMED",
            product=signal.product,
            screenshot_path=str(screenshot_path),
        )
        new_count = self.state_store.record_order(record)
        if self.position_store is not None:
            if signal.action == SignalAction.BUY:
                self.position_store.open_position(
                    OpenPosition(
                        symbol=signal.symbol,
                        entry_date=self.state_store.current_ist_date(),
                        entry_price=signal.entry_price or 0.0,
                        quantity=signal.quantity,
                        stop_loss=signal.stop_loss,
                        product=signal.product,
                    )
                )
            elif signal.action == SignalAction.SELL:
                self.position_store.close_position(signal.symbol)

        logger.info(
            "Order confirmed for %s (%s). Daily count: %d/%d",
            signal.symbol,
            status_text,
            new_count,
            self.state_store.daily_cap,
        )
        return ExecutionResult(
            executed=True,
            status="CONFIRMED",
            message=status_text,
            screenshot_path=screenshot_path,
        )
