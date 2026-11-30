"""Daily trade cap persistence backed by an atomic JSON state file."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_DAILY_TRADE_CAP = 3
DEFAULT_DAILY_BUY_SHARE_CAP = 1


class DailyTradeCapExceededError(RuntimeError):
    """Raised when an order is attempted after reaching the daily trade cap."""


class DailyBuyShareCapExceededError(DailyTradeCapExceededError):
    """Raised when a BUY exceeds the max 1 share/day limit."""


@dataclass(frozen=True)
class ExecutedOrderRecord:
    """Audit record for a single executed order."""

    timestamp_ist: str
    symbol: str
    action: str
    quantity: int
    order_type: str
    stop_loss: float | None
    limit_price: float | None
    status: str
    product: str = "Delivery"
    screenshot_path: str | None = None


class TradeStateStore:
    """Persists daily executed orders in JSON keyed by YYYY-MM-DD (IST)."""

    def __init__(
        self,
        state_file: str | Path = "trade_state.json",
        daily_cap: int = DEFAULT_DAILY_TRADE_CAP,
    ) -> None:
        if daily_cap < 1:
            raise ValueError("daily_cap must be at least 1")
        self.state_file = Path(state_file)
        self.daily_cap = daily_cap

    @staticmethod
    def current_ist_date(now: datetime | None = None) -> str:
        """Return today's calendar date in IST as YYYY-MM-DD."""
        dt = now.astimezone(IST) if now is not None else datetime.now(IST)
        return dt.strftime("%Y-%m-%d")

    def _read_all(self) -> dict[str, list[dict[str, Any]]]:
        if not self.state_file.exists():
            return {}
        raw = self.state_file.read_text(encoding="utf-8").strip()
        if not raw:
            return {}
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError(f"Expected JSON object in {self.state_file}")
        return data

    def _write_all_atomic(self, data: dict[str, list[dict[str, Any]]]) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            dir=str(self.state_file.parent),
            prefix=f".{self.state_file.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.state_file)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    def get_orders_for_date(self, date_key: str | None = None) -> list[dict[str, Any]]:
        """Return all persisted orders for the given YYYY-MM-DD date (defaults to today IST)."""
        key = date_key or self.current_ist_date()
        return list(self._read_all().get(key, []))

    def get_trade_count(self, date_key: str | None = None) -> int:
        """Return the number of executed trades recorded for the given date."""
        return len(self.get_orders_for_date(date_key))

    def remaining_trades(self, date_key: str | None = None) -> int:
        """Return how many trades remain before hitting the daily cap."""
        return max(0, self.daily_cap - self.get_trade_count(date_key))

    def can_place_trade(self, date_key: str | None = None) -> bool:
        """Return True iff the daily trade cap has not been reached."""
        return self.get_trade_count(date_key) < self.daily_cap

    def assert_can_place_trade(self, date_key: str | None = None) -> None:
        """Raise DailyTradeCapExceededError if the daily cap is reached."""
        key = date_key or self.current_ist_date()
        count = self.get_trade_count(key)
        if count >= self.daily_cap:
            raise DailyTradeCapExceededError(
                f"Daily trade cap reached ({count}/{self.daily_cap}) for {key}. "
                "Refusing new orders."
            )

    def get_daily_buy_shares(self, date_key: str | None = None) -> int:
        """Return total BUY shares executed on the given date."""
        orders = self.get_orders_for_date(date_key)
        return sum(
            int(o.get("quantity", 0))
            for o in orders
            if str(o.get("action", "")).upper() == "BUY"
        )

    def can_place_daily_buy(
        self, quantity: int = 1, date_key: str | None = None
    ) -> bool:
        """Return True iff adding quantity keeps daily BUY shares <= 1/day."""
        return (
            self.get_daily_buy_shares(date_key) + quantity
            <= DEFAULT_DAILY_BUY_SHARE_CAP
        )

    def assert_can_place_daily_buy(
        self, quantity: int = 1, date_key: str | None = None
    ) -> None:
        """Raise DailyBuyShareCapExceededError if daily BUY share cap is reached."""
        key = date_key or self.current_ist_date()
        used = self.get_daily_buy_shares(key)
        if used + quantity > DEFAULT_DAILY_BUY_SHARE_CAP:
            raise DailyBuyShareCapExceededError(
                f"Daily BUY share cap reached ({used}/{DEFAULT_DAILY_BUY_SHARE_CAP} "
                f"share) for {key}. Refusing new BUY."
            )

    def record_order(
        self,
        record: ExecutedOrderRecord,
        date_key: str | None = None,
    ) -> int:
        """Persist an executed order and return the updated count for that date."""
        key = date_key or self.current_ist_date()
        data = self._read_all()
        day_orders = data.setdefault(key, [])
        if len(day_orders) >= self.daily_cap:
            raise DailyTradeCapExceededError(
                f"Daily trade cap reached ({len(day_orders)}/{self.daily_cap}) for {key}."
            )
        day_orders.append(asdict(record))
        self._write_all_atomic(data)
        return len(day_orders)


@dataclass(frozen=True)
class OpenPosition:
    """Persisted swing or intraday position."""

    symbol: str
    entry_date: str  # YYYY-MM-DD (IST)
    entry_price: float
    quantity: int
    stop_loss: float | None = None
    highest_price: float | None = None
    product: str = "Delivery"


class PositionStore:
    """Persists open multi-day swing positions in an atomic JSON file."""

    def __init__(self, positions_file: str | Path = "positions_state.json") -> None:
        self.positions_file = Path(positions_file)

    def _read_all(self) -> dict[str, dict[str, Any]]:
        if not self.positions_file.exists():
            return {}
        raw = self.positions_file.read_text(encoding="utf-8").strip()
        if not raw:
            return {}
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError(f"Expected JSON object in {self.positions_file}")
        return data

    def _write_all_atomic(self, data: dict[str, dict[str, Any]]) -> None:
        self.positions_file.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            dir=str(self.positions_file.parent),
            prefix=f".{self.positions_file.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.positions_file)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    def get_position(self, symbol: str) -> OpenPosition | None:
        """Return the open position for symbol, or None if flat."""
        entry = self._read_all().get(symbol.upper())
        if not entry:
            return None
        return OpenPosition(**entry)

    def list_positions(self) -> list[OpenPosition]:
        """Return all currently open swing positions."""
        return [OpenPosition(**item) for item in self._read_all().values()]

    def total_invested(self) -> float:
        """Return total INR cost currently committed across all open positions."""
        return round(
            sum(pos.entry_price * pos.quantity for pos in self.list_positions()),
            2,
        )

    def remaining_budget(self, max_budget: float) -> float:
        """Return remaining INR budget available for new BUY orders."""
        return round(max(0.0, max_budget - self.total_invested()), 2)

    def can_afford(self, estimated_cost: float, max_budget: float) -> bool:
        """Return True iff estimated_cost fits within remaining_budget."""
        return (self.total_invested() + estimated_cost) <= max_budget

    def open_position(self, position: OpenPosition) -> None:
        """Persist a newly opened position."""
        data = self._read_all()
        if position.highest_price is None and position.entry_price > 0:
            position = OpenPosition(
                symbol=position.symbol,
                entry_date=position.entry_date,
                entry_price=position.entry_price,
                quantity=position.quantity,
                stop_loss=position.stop_loss,
                highest_price=position.entry_price,
                product=position.product,
            )
        data[position.symbol.upper()] = asdict(position)
        self._write_all_atomic(data)

    def update_highest_price(self, symbol: str, price: float) -> OpenPosition | None:
        """Update the peak price seen for an open position (for trailing stop-loss)."""
        key = symbol.upper()
        data = self._read_all()
        entry = data.get(key)
        if not entry:
            return None
        pos = OpenPosition(**entry)
        current_high = pos.highest_price if pos.highest_price is not None else pos.entry_price
        if price > current_high:
            updated = OpenPosition(
                symbol=pos.symbol,
                entry_date=pos.entry_date,
                entry_price=pos.entry_price,
                quantity=pos.quantity,
                stop_loss=pos.stop_loss,
                highest_price=round(price, 2),
                product=pos.product,
            )
            data[key] = asdict(updated)
            self._write_all_atomic(data)
            return updated
        return pos

    def close_position(self, symbol: str) -> bool:
        """Remove an open position after selling. Returns True if it existed."""
        data = self._read_all()
        removed = data.pop(symbol.upper(), None)
        if removed is None:
            return False
        self._write_all_atomic(data)
        return True
