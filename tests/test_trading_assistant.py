"""Unit tests for state persistence, signal strategy, and market-hours logic."""

from __future__ import annotations

import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

# Ensure project root is importable
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Stub playwright.sync_api if playwright is not installed in the test environment
if "playwright" not in sys.modules:
    playwright_mod = types.ModuleType("playwright")
    sync_api_mod = types.ModuleType("playwright.sync_api")

    class _TimeoutError(Exception):
        pass

    sync_api_mod.Locator = MagicMock
    sync_api_mod.Page = MagicMock
    sync_api_mod.TimeoutError = _TimeoutError
    sync_api_mod.sync_playwright = MagicMock()
    playwright_mod.sync_api = sync_api_mod
    sys.modules["playwright"] = playwright_mod
    sys.modules["playwright.sync_api"] = sync_api_mod

from audit_log import record_finding, record_latest_quote, setup_logging  # noqa: E402
from dashboard import build_dashboard_snapshot  # noqa: E402
from executor import OrderExecutor  # noqa: E402
from main import (  # noqa: E402
    build_strategy_config,
    is_within_market_hours,
    load_watchlist_symbols,
    parse_args,
    run_monitoring_loop,
)
from state import (  # noqa: E402
    DailyBuyShareCapExceededError,
    DailyTradeCapExceededError,
    ExecutedOrderRecord,
    OpenPosition,
    PositionStore,
    TradeStateStore,
)
from strategy import (  # noqa: E402
    OrderType,
    SignalAction,
    StrategyConfig,
    WatchlistQuote,
    WatchlistStrategy,
)

IST = ZoneInfo("Asia/Kolkata")


class TestTradeStateStore(unittest.TestCase):
    def test_enforces_daily_cap_across_restarts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "trade_state.json"
            store1 = TradeStateStore(state_file=state_path, daily_cap=3)

            for i in range(3):
                self.assertTrue(store1.can_place_trade("2026-11-30"))
                store1.record_order(
                    ExecutedOrderRecord(
                        timestamp_ist=f"2026-11-30T10:0{i}:00+05:30",
                        symbol="RELIANCE",
                        action="BUY",
                        quantity=1,
                        order_type="Market",
                        stop_loss=1250.0,
                        limit_price=None,
                        status="CONFIRMED",
                    ),
                    date_key="2026-11-30",
                )

            # Simulate mid-day restart with a fresh TradeStateStore instance
            store2 = TradeStateStore(state_file=state_path, daily_cap=3)
            self.assertEqual(store2.get_trade_count("2026-11-30"), 3)
            self.assertFalse(store2.can_place_trade("2026-11-30"))
            self.assertEqual(store2.remaining_trades("2026-11-30"), 0)

            with self.assertRaises(DailyTradeCapExceededError):
                store2.assert_can_place_trade("2026-11-30")

            # A different calendar date starts fresh
            self.assertTrue(store2.can_place_trade("2026-12-01"))
            self.assertEqual(store2.get_trade_count("2026-12-01"), 0)

    def test_position_store_persists_open_and_close(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pos_path = Path(tmpdir) / "positions_state.json"
            store1 = PositionStore(positions_file=pos_path)
            store1.open_position(
                OpenPosition(
                    symbol="RELIANCE",
                    entry_date="2026-11-30",
                    entry_price=1380.0,
                    quantity=2,
                    stop_loss=1338.6,
                )
            )

            store2 = PositionStore(positions_file=pos_path)
            loaded = store2.get_position("reliance")
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded.entry_date, "2026-11-30")
            self.assertEqual(loaded.quantity, 2)
            self.assertTrue(store2.close_position("RELIANCE"))
            self.assertIsNone(store2.get_position("RELIANCE"))

    def test_position_store_enforces_inr_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pos_path = Path(tmpdir) / "positions_state.json"
            store = PositionStore(positions_file=pos_path)
            store.open_position(
                OpenPosition(
                    symbol="RELIANCE",
                    entry_date="2026-11-30",
                    entry_price=1400.0,
                    quantity=1,
                )
            )
            self.assertEqual(store.total_invested(), 1400.0)
            self.assertEqual(store.remaining_budget(2500.0), 1100.0)
            self.assertTrue(store.can_afford(900.0, 2500.0))
            self.assertFalse(store.can_afford(1200.0, 2500.0))

    def test_daily_buy_max_one_share_per_day(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "trade_state.json"
            store = TradeStateStore(state_file=state_path, daily_cap=3)

            self.assertTrue(store.can_place_daily_buy(1, "2026-11-30"))
            store.record_order(
                ExecutedOrderRecord(
                    timestamp_ist="2026-11-30T10:00:00+05:30",
                    symbol="RELIANCE",
                    action="BUY",
                    quantity=1,
                    order_type="Market",
                    stop_loss=1340.0,
                    limit_price=None,
                    status="CONFIRMED",
                    product="Delivery",
                ),
                date_key="2026-11-30",
            )

            self.assertEqual(store.get_daily_buy_shares("2026-11-30"), 1)
            self.assertFalse(store.can_place_daily_buy(1, "2026-11-30"))
            with self.assertRaises(DailyBuyShareCapExceededError):
                store.assert_can_place_daily_buy(1, "2026-11-30")

            # Selling that 1 share same-day or later is still allowed under daily_cap=3
            self.assertTrue(store.can_place_trade("2026-11-30"))


class TestWatchlistStrategy(unittest.TestCase):
    def test_day1_pullback_take_profit_trailing_sl_and_5_day_exit(self) -> None:
        strategy = WatchlistStrategy(
            StrategyConfig(
                default_quantity=2,
                order_type=OrderType.MARKET,
                hold_days=5,
                buy_dip_pct=0.003,
                stop_loss_pct=0.03,
                take_profit_pct=0.06,
                trailing_activation_pct=0.02,
                trailing_stop_pct=0.02,
                min_history_points=3,
            )
        )

        # Insufficient history -> HOLD
        hold_insufficient = strategy.evaluate(
            WatchlistQuote(symbol="TCS", last_price=4000.0, recent_prices=(4000.0, 4000.0))
        )
        self.assertEqual(hold_insufficient.action, SignalAction.HOLD)

        # Outlier quote (>20% jump) -> HOLD
        outlier_hold = strategy.evaluate(
            WatchlistQuote(
                symbol="RELIANCE",
                last_price=4160.0,
                recent_prices=(1380.0, 1385.0, 1383.0),
            )
        )
        self.assertEqual(outlier_hold.action, SignalAction.HOLD)

        # Pullback + bounce on Day 1 -> BUY with 3% SL
        buy_sig = strategy.evaluate(
            WatchlistQuote(
                symbol="RELIANCE",
                last_price=995.0,
                recent_prices=(1000.0, 1000.0, 994.0),
            )
        )
        self.assertEqual(buy_sig.action, SignalAction.BUY)
        self.assertEqual(buy_sig.quantity, 2)
        self.assertEqual(buy_sig.stop_loss, 965.15)

        # Position that peaked at 1040 (+4%) -> trailing SL ratchets to 1019.20
        position = OpenPosition(
            symbol="RELIANCE",
            entry_date="2026-11-30",
            entry_price=1000.0,
            quantity=2,
            stop_loss=970.0,
            highest_price=1040.0,
        )

        # Day 2 pullback to 1018 -> trailing SL (1019.20) locks in profit
        trailing_sell = strategy.evaluate(
            WatchlistQuote(symbol="RELIANCE", last_price=1018.0, recent_prices=(1035.0, 1030.0, 1025.0)),
            open_position=position,
            current_date="2026-12-02",
        )
        self.assertEqual(trailing_sell.action, SignalAction.SELL)
        self.assertIn("Stop-loss", trailing_sell.reason)

        # Day 2 surge to 1060 (+6%) -> take-profit SELL
        tp_sell = strategy.evaluate(
            WatchlistQuote(symbol="RELIANCE", last_price=1060.0, recent_prices=(1030.0, 1040.0, 1050.0)),
            open_position=position,
            current_date="2026-12-02",
        )
        self.assertEqual(tp_sell.action, SignalAction.SELL)
        self.assertIn("Take-profit", tp_sell.reason)

        # Day 5 time-based exit
        time_sell = strategy.evaluate(
            WatchlistQuote(symbol="RELIANCE", last_price=1025.0, recent_prices=(1020.0, 1022.0, 1024.0)),
            open_position=position,
            current_date="2026-12-05",
        )
        self.assertEqual(time_sell.action, SignalAction.SELL)
        self.assertIn("Swing hold target", time_sell.reason)

    def test_intraday_mode_defaults_cutoff_and_square_off(self) -> None:
        from datetime import time as dt_time

        intraday_args = parse_args(["--intraday"])
        cfg = build_strategy_config(intraday_args)
        self.assertEqual(cfg.product, "Intraday")
        self.assertEqual(cfg.min_history_points, 10)
        self.assertEqual(cfg.take_profit_pct, 0.015)
        self.assertEqual(cfg.stop_loss_pct, 0.01)

        strategy = WatchlistStrategy(cfg)
        baseline_10 = (310.0, 310.0, 310.0, 310.0, 310.0, 310.0, 310.0, 310.0, 309.0, 307.5)

        # Before 14:45 IST -> BUY on dip + bounce
        buy_sig = strategy.evaluate(
            WatchlistQuote(symbol="ITC", last_price=308.0, recent_prices=baseline_10),
            current_date="2026-12-01",
            current_time_ist=dt_time(10, 30),
        )
        self.assertEqual(buy_sig.action, SignalAction.BUY)
        self.assertEqual(buy_sig.product, "Intraday")
        self.assertEqual(buy_sig.quantity, 1)

        # Falling knife (still making lower ticks) -> HOLD
        falling_knife = strategy.evaluate(
            WatchlistQuote(symbol="ITC", last_price=307.0, recent_prices=baseline_10),
            current_date="2026-12-01",
            current_time_ist=dt_time(10, 30),
        )
        self.assertEqual(falling_knife.action, SignalAction.HOLD)
        self.assertIn("bounce", falling_knife.reason.lower())

        # Broader downtrend (>1.5% drop across window) -> HOLD even on bounce
        downtrend_history = (320.0, 320.0, 319.0, 318.0, 317.0, 312.0, 311.0, 310.0, 309.0, 308.0)
        downtrend_hold = strategy.evaluate(
            WatchlistQuote(symbol="ITC", last_price=308.5, recent_prices=downtrend_history),
            current_date="2026-12-01",
            current_time_ist=dt_time(10, 30),
        )
        self.assertEqual(downtrend_hold.action, SignalAction.HOLD)
        self.assertIn("downtrend", downtrend_hold.reason.lower())

        # At 14:46 IST when flat -> HOLD (past intraday entry cutoff)
        cutoff_hold = strategy.evaluate(
            WatchlistQuote(symbol="ITC", last_price=308.0, recent_prices=baseline_10),
            current_date="2026-12-01",
            current_time_ist=dt_time(14, 46),
        )
        self.assertEqual(cutoff_hold.action, SignalAction.HOLD)
        self.assertIn("cutoff", cutoff_hold.reason.lower())

        # Holding Intraday position at 15:10 IST -> forced square-off SELL
        pos = OpenPosition(
            symbol="ITC",
            entry_date="2026-12-01",
            entry_price=308.0,
            quantity=1,
            stop_loss=304.92,
            highest_price=309.0,
            product="Intraday",
        )
        sq_off = strategy.evaluate(
            WatchlistQuote(symbol="ITC", last_price=309.0, recent_prices=(308.5, 309.0, 309.0)),
            open_position=pos,
            current_date="2026-12-01",
            current_time_ist=dt_time(15, 10),
        )
        self.assertEqual(sq_off.action, SignalAction.SELL)
        self.assertEqual(sq_off.product, "Intraday")
        self.assertIn("square-off", sq_off.reason.lower())


class TestMarketHoursAndExecutor(unittest.TestCase):
    def test_market_hours_ist(self) -> None:
        # Monday 2026-11-30
        self.assertFalse(is_within_market_hours(datetime(2026, 11, 30, 9, 14, tzinfo=IST)))
        self.assertTrue(is_within_market_hours(datetime(2026, 11, 30, 9, 15, tzinfo=IST)))
        self.assertTrue(is_within_market_hours(datetime(2026, 11, 30, 15, 30, tzinfo=IST)))
        self.assertFalse(is_within_market_hours(datetime(2026, 11, 30, 15, 31, tzinfo=IST)))
        # Sunday 2026-11-29
        self.assertFalse(is_within_market_hours(datetime(2026, 11, 29, 11, 0, tzinfo=IST)))

    def test_parse_rupee_price(self) -> None:
        self.assertEqual(OrderExecutor.parse_rupee_price("₹2,450.75"), 2450.75)
        self.assertEqual(OrderExecutor.parse_rupee_price("1234"), 1234.0)
        self.assertIsNone(OrderExecutor.parse_rupee_price("N/A"))

    def test_dry_run_flag_parsing(self) -> None:
        args = parse_args(["--dry-run", "--watchlist", "RELIANCE,TCS"])
        self.assertTrue(args.dry_run)
        self.assertEqual(args.watchlist, "RELIANCE,TCS")

    def test_load_watchlist_symbols_from_file_and_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            wl_path = Path(tmpdir) / "wl.txt"
            wl_path.write_text(
                "# comment\nreliance\nTCS, INFY # inline comment\nRELIANCE\n",
                encoding="utf-8",
            )
            symbols = load_watchlist_symbols("", str(wl_path))
            self.assertEqual(symbols, ["RELIANCE", "TCS", "INFY"])

    def test_record_finding_and_setup_logging(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = setup_logging(tmpdir)
            self.assertEqual(log_file.name, "trading_assistant.log")
            findings_path = Path(tmpdir) / "findings.jsonl"
            record_finding("TEST_EVENT", {"symbol": "RELIANCE"}, findings_file=findings_path)
            content = findings_path.read_text(encoding="utf-8")
            self.assertIn("TEST_EVENT", content)
            self.assertIn("RELIANCE", content)

    def test_monitoring_loop_skips_flat_symbols_when_daily_buy_cap_used_but_still_checks_held(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state_store = TradeStateStore(Path(tmpdir) / "trade_state.json", daily_cap=3)
            pos_store = PositionStore(Path(tmpdir) / "positions_state.json")
            today = state_store.current_ist_date()

            # Already bought 1 share of RELIANCE today -> daily BUY cap (1/1) is exhausted
            state_store.record_order(
                ExecutedOrderRecord(
                    timestamp_ist=f"{today}T09:30:00+05:30",
                    symbol="RELIANCE",
                    action="BUY",
                    quantity=1,
                    order_type="Market",
                    stop_loss=1300.0,
                    limit_price=None,
                    status="CONFIRMED",
                ),
                date_key=today,
            )
            # Holding INFY from an earlier day -> must still be checked for SELL!
            pos_store.open_position(
                OpenPosition(
                    symbol="INFY",
                    entry_date="2020-01-01",
                    entry_price=1500.0,
                    quantity=1,
                    stop_loss=1455.0,
                )
            )

            executor = MagicMock()
            executor.dry_run = True
            executor.fetch_symbol_price.return_value = 1510.0

            def _stop_after_one_cycle(_seconds: float) -> None:
                raise KeyboardInterrupt

            strategy = WatchlistStrategy(StrategyConfig(hold_days=5))
            with (
                unittest.mock.patch("main.time.sleep", side_effect=_stop_after_one_cycle),
                unittest.mock.patch("main.record_latest_quote"),
                unittest.mock.patch("main.record_finding"),
            ):
                with self.assertRaises(KeyboardInterrupt):
                    run_monitoring_loop(
                        page=MagicMock(),
                        symbols=["TCS", "INFY"],
                        state_store=state_store,
                        position_store=pos_store,
                        strategy=strategy,
                        executor=executor,
                        poll_interval=0.01,
                        ignore_market_hours=True,
                    )

            # TCS (flat) was skipped; only INFY (held) was evaluated for SELL
            executor.fetch_symbol_price.assert_called_once_with("INFY")
            executor.execute_signal.assert_called_once()
            executed_sig = executor.execute_signal.call_args[0][0]
            self.assertEqual(executed_sig.symbol, "INFY")
            self.assertEqual(executed_sig.action, SignalAction.SELL)

    def test_dashboard_snapshot_aggregates_dry_and_live_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            store = TradeStateStore(root / "trade_state.json", daily_cap=3)
            today = store.current_ist_date()
            store.record_order(
                ExecutedOrderRecord(
                    timestamp_ist=f"{today}T10:00:00+05:30",
                    symbol="RELIANCE",
                    action="BUY",
                    quantity=1,
                    order_type="Market",
                    stop_loss=1340.0,
                    limit_price=None,
                    status="CONFIRMED",
                    product="Delivery",
                ),
                date_key=today,
            )
            record_finding(
                "ORDER_DRY_RUN",
                {"symbol": "TCS", "action": "BUY"},
                findings_file=root / "logs" / "findings.jsonl",
            )
            record_latest_quote(
                symbol="RELIANCE",
                price=1400.0,
                action="HOLD",
                reason="Collecting samples",
                quotes_file=root / "logs" / "quotes.json",
            )
            pos_store = PositionStore(root / "positions_state.json")
            pos_store.open_position(
                OpenPosition(
                    symbol="RELIANCE",
                    entry_date=today,
                    entry_price=1350.0,
                    quantity=1,
                    stop_loss=1309.5,
                )
            )
            shot_dir = root / "logs" / "screenshots"
            shot_dir.mkdir(parents=True, exist_ok=True)
            (shot_dir / "20261130_TCS_BUY_dry_run.png").write_bytes(b"\x89PNG\r\n\x1a\n")

            snap = build_dashboard_snapshot(root)
            self.assertEqual(snap["summary"]["daily_trades_used"], 1)
            self.assertEqual(snap["summary"]["daily_buy_shares_used"], 1)
            self.assertEqual(snap["summary"]["live_orders_total"], 1)
            self.assertEqual(snap["summary"]["dry_runs_total"], 1)
            self.assertEqual(len(snap["latest_quotes"]), 1)
            self.assertEqual(snap["open_positions"][0]["pnl_rs"], 50.0)
            self.assertEqual(len(snap["screenshots"]), 1)
            self.assertEqual(snap["screenshots"][0]["kind"], "DRY_RUN")

    def test_stale_first_sample_recovers_after_two_consistent_quotes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state_store = TradeStateStore(Path(tmpdir) / "trade_state.json", daily_cap=3)
            pos_store = PositionStore(Path(tmpdir) / "positions_state.json")

            executor = MagicMock()
            executor.dry_run = True
            # First sample is poisoned (2600), next two are real (310, 311)
            prices = iter([2600.0, 310.0, 311.0])
            executor.fetch_symbol_price.side_effect = lambda _sym: next(prices)

            sleep_calls = 0

            def _stop_after_three(_seconds: float) -> None:
                nonlocal sleep_calls
                sleep_calls += 1
                if sleep_calls >= 3:
                    raise KeyboardInterrupt

            strategy = WatchlistStrategy(StrategyConfig(min_history_points=3))
            with (
                unittest.mock.patch("main.time.sleep", side_effect=_stop_after_three),
                unittest.mock.patch("main.record_latest_quote"),
                unittest.mock.patch("main.record_finding"),
            ):
                with self.assertRaises(KeyboardInterrupt):
                    run_monitoring_loop(
                        page=MagicMock(),
                        symbols=["ITC"],
                        state_store=state_store,
                        position_store=pos_store,
                        strategy=strategy,
                        executor=executor,
                        poll_interval=0.01,
                        ignore_market_hours=True,
                    )

            # Should not attempt a BUY on stale/outlier ticks
            executor.execute_signal.assert_not_called()

    def test_intraday_run_ignores_delivery_swing_positions(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state_store = TradeStateStore(Path(tmpdir) / "trade_state.json", daily_cap=3)
            pos_store = PositionStore(Path(tmpdir) / "positions_state.json")
            # Existing Delivery swing holding should NOT be fetched/squared-off in --intraday mode
            pos_store.open_position(
                OpenPosition(
                    symbol="ITC",
                    entry_date="2026-11-30",
                    entry_price=310.0,
                    quantity=1,
                    stop_loss=300.7,
                    product="Delivery",
                )
            )
            executor = MagicMock()
            executor.dry_run = True
            strategy = WatchlistStrategy(StrategyConfig(product="Intraday"))

            with unittest.mock.patch("main.time.sleep", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    run_monitoring_loop(
                        page=MagicMock(),
                        symbols=["ITC"],
                        state_store=state_store,
                        position_store=pos_store,
                        strategy=strategy,
                        executor=executor,
                        poll_interval=0.01,
                        ignore_market_hours=True,
                    )

            executor.fetch_symbol_price.assert_not_called()
            executor.execute_signal.assert_not_called()


if __name__ == "__main__":
    unittest.main()
