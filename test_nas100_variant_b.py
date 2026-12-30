import tempfile
import unittest
from pathlib import Path

from nas100_variant_b_strategy import (
    BLOCKED_WARSAW_HOURS, MAX_RANGE_WIDTH, MIN_RANGE_WIDTH,
    M15_PIVOT_LEFT, M15_PIVOT_RIGHT, M1_TRAIL_LEFT, M1_TRAIL_RIGHT,
    RANGE_TTL_M15_BARS, VariantBStrategy, pivot_at, resample_m15,
)


def candle(t, o=100.0, h=100.0, l=99.0, c=100.0):
    return {"time": t, "open": o, "high": h, "low": l, "close": c, "volume": 1.0}


class VariantBConfigTests(unittest.TestCase):
    def test_exact_b_parameters(self):
        self.assertAlmostEqual(MIN_RANGE_WIDTH, 0.004)
        self.assertAlmostEqual(MAX_RANGE_WIDTH, 0.015)
        self.assertEqual((M15_PIVOT_LEFT, M15_PIVOT_RIGHT), (3, 3))
        self.assertEqual(RANGE_TTL_M15_BARS, 16)
        self.assertEqual((M1_TRAIL_LEFT, M1_TRAIL_RIGHT), (2, 2))
        self.assertEqual(BLOCKED_WARSAW_HOURS, (14, 23))

    def test_m15_resample_requires_15_contiguous_minutes(self):
        bars = [candle(1_800_000_000 + i * 60) for i in range(15)]
        self.assertEqual(len(resample_m15(bars)), 1)
        self.assertEqual(len(resample_m15(bars[:-1])), 0)
        broken = list(bars)
        broken[7] = candle(1_800_000_000 + 8 * 60)
        self.assertEqual(len(resample_m15(broken)), 0)

    def test_3_3_pivot_is_not_confirmed_before_three_right_bars(self):
        bars = [candle(1_800_000_000 + i * 900, h=100.0, l=90.0) for i in range(7)]
        bars[3]["high"] = 110.0
        self.assertIsNone(pivot_at(bars[:6], 3, 3, 3))
        self.assertEqual(pivot_at(bars, 3, 3, 3), ("H", 110.0))


class VariantBBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.strategy = VariantBStrategy()

    def _seed_range_and_oco(self, armed_at=1_800_000_000):
        st = self.strategy.state
        st["range"] = {
            "key": "test-range", "high": 101.0, "low": 99.0, "mid": 100.0,
            "width_pct": 2.0, "formed_at": armed_at - 900,
            "expires_at": armed_at + 16 * 900, "status": "ARMED", "armed_at": armed_at,
        }
        st["oco"] = {"buy_stop": 101.0, "sell_stop": 99.0, "armed_at": armed_at,
                     "expires_at": armed_at + 16 * 900, "range_key": "test-range"}
        st["last_m1"] = armed_at
        st["last_close"] = 100.0

    def test_entry_is_not_filled_on_oco_arming_candle(self):
        self._seed_range_and_oco()
        bar = candle(1_800_000_000, h=102.0, l=98.0)
        events, trade = self.strategy.process_bar(bar, [bar])
        self.assertIsNone(self.strategy.state["position"])
        self.assertIsNone(trade)

    def test_entry_uses_midpoint_initial_stop_and_next_candle_trigger(self):
        self._seed_range_and_oco()
        t = 1_800_000_060
        bar = candle(t, h=101.2, l=100.2)
        events, trade = self.strategy.process_bar(bar, [candle(t-240), candle(t-180), candle(t-120), candle(t-60), bar])
        pos = self.strategy.state["position"]
        self.assertEqual(pos["direction"], "LONG")
        self.assertEqual(pos["entry"], 101.0)
        self.assertEqual(pos["initial_sl"], 100.0)
        self.assertEqual(pos["sl"], 100.0)
        self.assertTrue(any(x["event"] == "PAPER_ENTRY" for x in events))

    def test_both_oco_boundaries_in_one_m1_are_excluded(self):
        self._seed_range_and_oco()
        t = 1_800_000_060
        bar = candle(t, h=101.2, l=98.8)
        events, _ = self.strategy.process_bar(bar, [candle(t-240), candle(t-180), candle(t-120), candle(t-60), bar])
        self.assertIsNone(self.strategy.state["position"])
        self.assertIsNone(self.strategy.state["oco"])
        self.assertTrue(any(x["event"] == "AMBIGUOUS_DUAL_TRIGGER" for x in events))

    def test_trailing_uses_confirmed_m1_2_2_pivot_without_activation_threshold(self):
        t = 1_800_000_300
        st = self.strategy.state
        st["last_m1"] = t - 60
        st["last_close"] = 101.0
        st["position"] = {
            "direction": "LONG", "entry": 101.0, "entry_ts": t - 600,
            "sl": 100.0, "initial_sl": 100.0, "last_pivot_time": None,
            "mfe": 0.0, "mae": 0.0, "range_key": "r", "range_high": 102.0, "range_low": 99.0,
        }
        history = [candle(t - 240, h=102.0, l=101.0),
                   candle(t - 180, h=102.0, l=100.8),
                   candle(t - 120, h=101.8, l=100.5),
                   candle(t - 60, h=102.0, l=100.9),
                   candle(t, h=102.1, l=101.0)]
        events, trade = self.strategy.process_bar(history[-1], history)
        self.assertIsNone(trade)
        self.assertEqual(self.strategy.state["position"]["sl"], 100.5)
        self.assertTrue(any(x["event"] == "TRAIL_UPDATE" for x in events))

    def test_stop_is_checked_before_trailing_update(self):
        t = 1_800_000_300
        st = self.strategy.state
        st["last_m1"] = t - 60
        st["last_close"] = 100.0
        st["position"] = {
            "direction": "LONG", "entry": 101.0, "entry_ts": t - 600,
            "sl": 100.0, "initial_sl": 100.0, "last_pivot_time": None,
            "mfe": 0.0, "mae": 0.0, "range_key": "r", "range_high": 101.0, "range_low": 99.0,
        }
        history = [candle(t - 240, h=103, l=101), candle(t - 180, h=102, l=100.8),
                   candle(t - 120, h=102, l=100.5), candle(t - 60, h=102, l=100.4),
                   candle(t, h=102, l=99.5)]
        events, trade = self.strategy.process_bar(history[-1], history)
        self.assertIsNotNone(trade)
        self.assertEqual(trade["exit_reason"], "SL")
        self.assertEqual(trade["exit"], 100.0)

    def test_gap_resets_setup_and_force_closes_open_position(self):
        t0 = 1_800_000_000
        st = self.strategy.state
        st["last_m1"] = t0
        st["last_close"] = 100.5
        st["range"] = {"key": "r"}
        st["oco"] = {"range_key": "r"}
        st["position"] = {
            "direction": "LONG", "entry": 101.0, "entry_ts": t0 - 600,
            "sl": 100.0, "initial_sl": 100.0, "last_pivot_time": None,
            "mfe": 0.0, "mae": 0.0, "range_key": "r", "range_high": 101.0, "range_low": 99.0,
        }
        t1 = t0 + 120
        bar = candle(t1)
        events, trade = self.strategy.process_bar(bar, [bar])
        self.assertEqual(trade["exit_reason"], "DATA_GAP")
        self.assertEqual(trade["exit"], 100.5)
        self.assertIsNone(self.strategy.state["range"])
        self.assertIsNone(self.strategy.state["oco"])
        self.assertTrue(any(x["event"] == "SETUP_RESET_DATA_GAP" for x in events))

    def test_state_round_trip(self):
        self.strategy.state["last_m1"] = 123
        self.strategy.state["last_price"] = 100.25
        restored = VariantBStrategy(self.strategy.export_state())
        self.assertEqual(restored.state["last_m1"], 123)
        self.assertEqual(restored.state["last_price"], 100.25)


class VariantBRuntimeCompatibilityTests(unittest.TestCase):
    def test_runtime_database_schema_matches_existing_results_page(self):
        import nas100_variant_b_engine as engine
        old_path = engine.DB_PATH
        try:
            with tempfile.TemporaryDirectory() as tmp:
                engine.DB_PATH = str(Path(tmp) / "variant_b.sqlite3")
                engine.init_db()
                with engine.db() as conn:
                    trade_cols = {r["name"] for r in conn.execute("PRAGMA table_info(trades)")}
                    event_cols = {r["name"] for r in conn.execute("PRAGMA table_info(events)")}
                self.assertTrue({"closed_at", "symbol", "direction", "entry", "exit", "exit_reason", "pnl_points", "r_multiple"}.issubset(trade_cols))
                self.assertTrue({"ts", "symbol", "event", "price", "details"}.issubset(event_cols))
        finally:
            engine.DB_PATH = old_path


if __name__ == "__main__":
    unittest.main()
