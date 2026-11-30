"""Decoupled signal engine supporting Delivery swing and dedicated Intraday modes."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time as dt_time
from enum import Enum
from statistics import mean
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from state import OpenPosition

INTRADAY_LAST_ENTRY_IST = dt_time(14, 45)
INTRADAY_SQUARE_OFF_IST = dt_time(15, 10)


class SignalAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


class OrderType(str, Enum):
    MARKET = "Market"
    LIMIT = "Limit"


@dataclass(frozen=True)
class WatchlistQuote:
    """Latest price snapshot and recent history for a single symbol."""

    symbol: str
    last_price: float
    recent_prices: tuple[float, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class TradeSignal:
    """Structured trading decision produced by the signal engine."""

    action: SignalAction
    symbol: str
    quantity: int
    order_type: OrderType
    product: str = "Delivery"
    stop_loss: float | None = None
    limit_price: float | None = None
    entry_price: float | None = None
    reason: str = ""


@dataclass(frozen=True)
class StrategyConfig:
    """Parameters governing pullback entry, trend/bounce filters, R:R exits, and hold window."""

    default_quantity: int = 1
    order_type: OrderType = OrderType.MARKET
    product: str = "Delivery"  # "Delivery" or "Intraday"
    hold_days: int = 5  # Max hold window for Delivery swing (5-6 calendar days)
    buy_dip_pct: float = 0.003  # 0.3% pullback below rolling mean avoids chasing spikes
    stop_loss_pct: float = 0.03  # 3.0% initial protective stop-loss
    take_profit_pct: float = 0.06  # 6.0% target (2:1 reward-to-risk)
    trailing_activation_pct: float = 0.02  # Activate trailing stop once +2.0% in profit
    trailing_stop_pct: float = 0.02  # Trail 2.0% below peak price
    min_history_points: int = 5  # Longer baseline avoids reacting to 3-minute noise
    require_bounce: bool = True  # Wait until price stops falling (last >= prev)
    max_downtrend_pct: float = 0.015  # Skip entry if recent half-window fell >1.5% vs earlier half
    max_single_tick_jump_pct: float = 0.20  # Reject >20% outlier quote spikes (circuit/DOM glitch)


class WatchlistStrategy:
    """Evaluates quotes for Delivery swing or dedicated Intraday trading."""

    def __init__(self, config: StrategyConfig | None = None) -> None:
        self.config = config or StrategyConfig()

    @property
    def is_intraday(self) -> bool:
        return self.config.product.lower() == "intraday"

    def _is_outlier(self, quote: WatchlistQuote) -> bool:
        if not quote.recent_prices:
            return False
        baseline = mean(quote.recent_prices)
        if baseline <= 0:
            return True
        return abs(quote.last_price - baseline) / baseline > self.config.max_single_tick_jump_pct

    def _effective_stop_loss(self, position: OpenPosition) -> float | None:
        """Compute active stop-loss, ratcheting up via trailing stop once in profit."""
        base_sl = position.stop_loss
        if position.entry_price <= 0:
            return base_sl

        peak = position.highest_price if position.highest_price is not None else position.entry_price
        gain_from_entry = (peak - position.entry_price) / position.entry_price
        if gain_from_entry >= self.config.trailing_activation_pct:
            trailing_sl = round(peak * (1.0 - self.config.trailing_stop_pct), 2)
            # Never trail below entry price once trailing is active
            trailing_sl = max(trailing_sl, round(position.entry_price, 2))
            if base_sl is None:
                return trailing_sl
            return max(base_sl, trailing_sl)
        return base_sl

    def _sell_signal(self, symbol: str, quantity: int, price: float, reason: str) -> TradeSignal:
        limit_price = round(price, 2) if self.config.order_type == OrderType.LIMIT else None
        return TradeSignal(
            action=SignalAction.SELL,
            symbol=symbol,
            quantity=quantity,
            order_type=self.config.order_type,
            product=self.config.product,
            stop_loss=None,
            limit_price=limit_price,
            reason=reason,
        )

    def evaluate(
        self,
        quote: WatchlistQuote,
        open_position: OpenPosition | None = None,
        current_date: str | None = None,
        current_time_ist: dt_time | None = None,
    ) -> TradeSignal:
        """Evaluate a symbol quote against risk controls and any open position."""
        if quote.last_price <= 0:
            return TradeSignal(
                action=SignalAction.HOLD,
                symbol=quote.symbol,
                quantity=0,
                order_type=self.config.order_type,
                product=self.config.product,
                stop_loss=None,
                reason="Invalid non-positive price",
            )

        if self._is_outlier(quote):
            return TradeSignal(
                action=SignalAction.HOLD,
                symbol=quote.symbol,
                quantity=0,
                order_type=self.config.order_type,
                product=self.config.product,
                stop_loss=open_position.stop_loss if open_position else None,
                reason=f"Ignored outlier quote ₹{quote.last_price:.2f} (>20% jump)",
            )

        # --- Exit logic for an existing position ---
        if open_position is not None:
            if (
                self.is_intraday
                and current_time_ist is not None
                and current_time_ist >= INTRADAY_SQUARE_OFF_IST
            ):
                return self._sell_signal(
                    quote.symbol,
                    open_position.quantity,
                    quote.last_price,
                    f"Intraday square-off before broker auto-close ({current_time_ist.strftime('%H:%M')} IST >= 15:10)",
                )

            if open_position.entry_price > 0:
                take_profit_price = round(
                    open_position.entry_price * (1.0 + self.config.take_profit_pct), 2
                )
                if quote.last_price >= take_profit_price:
                    return self._sell_signal(
                        quote.symbol,
                        open_position.quantity,
                        quote.last_price,
                        f"Take-profit hit at ₹{quote.last_price:.2f} "
                        f"(target ₹{take_profit_price:.2f}, +{self.config.take_profit_pct:.1%})",
                    )

            active_sl = self._effective_stop_loss(open_position)
            if active_sl is not None and quote.last_price <= active_sl:
                return self._sell_signal(
                    quote.symbol,
                    open_position.quantity,
                    quote.last_price,
                    f"Stop-loss triggered at ₹{quote.last_price:.2f} (active SL ₹{active_sl:.2f})",
                )

            today = date.fromisoformat(current_date) if current_date else date.today()
            entry_dt = date.fromisoformat(open_position.entry_date)
            days_held = (today - entry_dt).days

            if not self.is_intraday and days_held >= self.config.hold_days:
                return self._sell_signal(
                    quote.symbol,
                    open_position.quantity,
                    quote.last_price,
                    f"Swing hold target reached ({days_held} days held >= {self.config.hold_days} days)",
                )

            hold_msg = (
                f"Holding intraday position (active SL ₹{active_sl:.2f})"
                if self.is_intraday and active_sl is not None
                else f"Holding swing position (day {days_held}/{self.config.hold_days}, active SL ₹{active_sl:.2f})"
                if active_sl is not None
                else f"Holding position (day {days_held}/{self.config.hold_days})"
            )
            return TradeSignal(
                action=SignalAction.HOLD,
                symbol=quote.symbol,
                quantity=0,
                order_type=self.config.order_type,
                product=self.config.product,
                stop_loss=active_sl,
                reason=hold_msg,
            )

        # --- Entry logic when flat ---
        if (
            self.is_intraday
            and current_time_ist is not None
            and current_time_ist >= INTRADAY_LAST_ENTRY_IST
        ):
            return TradeSignal(
                action=SignalAction.HOLD,
                symbol=quote.symbol,
                quantity=0,
                order_type=self.config.order_type,
                product=self.config.product,
                stop_loss=None,
                reason=f"Past intraday entry cutoff (14:45 IST; now {current_time_ist.strftime('%H:%M')})",
            )

        history = quote.recent_prices
        if len(history) < self.config.min_history_points:
            return TradeSignal(
                action=SignalAction.HOLD,
                symbol=quote.symbol,
                quantity=0,
                order_type=self.config.order_type,
                product=self.config.product,
                stop_loss=None,
                reason=(
                    f"Collecting initial price samples ({len(history)}/"
                    f"{self.config.min_history_points})"
                ),
            )

        baseline = mean(history)
        if baseline <= 0:
            return TradeSignal(
                action=SignalAction.HOLD,
                symbol=quote.symbol,
                quantity=0,
                order_type=self.config.order_type,
                product=self.config.product,
                stop_loss=None,
                reason="Invalid baseline mean",
            )

        deviation = (quote.last_price - baseline) / baseline
        if deviation <= -self.config.buy_dip_pct:
            # Anti-falling-knife check 1: wait until the quote stops making fresh lows
            if self.config.require_bounce and quote.last_price < history[-1]:
                return TradeSignal(
                    action=SignalAction.HOLD,
                    symbol=quote.symbol,
                    quantity=0,
                    order_type=self.config.order_type,
                    product=self.config.product,
                    stop_loss=None,
                    reason=(
                        f"Waiting for bounce (₹{quote.last_price:.2f} still below "
                        f"prev ₹{history[-1]:.2f})"
                    ),
                )

            # Anti-falling-knife check 2: skip dips in a broader session downtrend
            if len(history) >= 4:
                mid = len(history) // 2
                older_mean = mean(history[:mid])
                recent_mean = mean(history[mid:])
                if older_mean > 0:
                    trend_change = (recent_mean - older_mean) / older_mean
                    if trend_change < -self.config.max_downtrend_pct:
                        return TradeSignal(
                            action=SignalAction.HOLD,
                            symbol=quote.symbol,
                            quantity=0,
                            order_type=self.config.order_type,
                            product=self.config.product,
                            stop_loss=None,
                            reason=(
                                f"Skipping dip: broader downtrend ({trend_change:+.2%})"
                            ),
                        )

            stop_loss = round(quote.last_price * (1.0 - self.config.stop_loss_pct), 2)
            limit_price = (
                round(quote.last_price, 2)
                if self.config.order_type == OrderType.LIMIT
                else None
            )
            qty = 1 if self.is_intraday else self.config.default_quantity
            mode_label = "Intraday" if self.is_intraday else f"Day-1 swing (hold {self.config.hold_days}d)"
            return TradeSignal(
                action=SignalAction.BUY,
                symbol=quote.symbol,
                quantity=qty,
                order_type=self.config.order_type,
                product=self.config.product,
                stop_loss=stop_loss,
                limit_price=limit_price,
                entry_price=round(quote.last_price, 2),
                reason=(
                    f"{mode_label} pullback entry at ₹{quote.last_price:.2f} "
                    f"({deviation:+.2%} vs mean ₹{baseline:.2f}, SL ₹{stop_loss:.2f})"
                ),
            )

        return TradeSignal(
            action=SignalAction.HOLD,
            symbol=quote.symbol,
            quantity=0,
            order_type=self.config.order_type,
            product=self.config.product,
            stop_loss=None,
            reason=f"Waiting for pullback ({deviation:+.2%} vs mean ₹{baseline:.2f})",
        )

    def evaluate_watchlist(self, quotes: list[WatchlistQuote]) -> list[TradeSignal]:
        """Evaluate all watchlist quotes without position context."""
        return [self.evaluate(quote) for quote in quotes]
