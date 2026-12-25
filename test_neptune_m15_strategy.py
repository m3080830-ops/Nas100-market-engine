import tempfile
import unittest
from pathlib import Path
import oco_engine as e

def candle(i, high=100.0, low=100.0):
    return {"time": 1_800_000_000 + i*900, "open":100.0,
            "high":high, "low":low, "close":100.0, "volume":1.0}

class NeptuneM15StrategyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        e.DB_PATH=str(Path(self.tmp.name)/"test.sqlite3")
        e.init_db()
        self.sym="NAS100_USDT"
        e.STATE[self.sym]=e._empty_state()

    def tearDown(self):
        self.tmp.cleanup()

    def test_strategy_configuration_has_no_fixed_tp(self):
        self.assertEqual(e.RANGE_TIMEFRAME,"Min15")
        self.assertEqual(e.RANGE_BARS,12)
        self.assertAlmostEqual(e.MIN_RANGE_PCT,0.005)
        self.assertAlmostEqual(e.MAX_RANGE_PCT,0.015)
        self.assertEqual(e.RANGE_TTL_BARS,16)
        self.assertAlmostEqual(e.TRAIL_ACTIVATION_R,0.5)
        self.assertEqual(e.TP_R_MULTIPLE,0.0)

    def test_older_more_extreme_swings_beat_newer_local_pivots(self):
        bars=[candle(i,100.0,100.0) for i in range(12)]
        bars[3]["high"]=100.6       # older, structurally higher high
        bars[8]["high"]=100.3       # newer, lower local high
        bars[6]["low"]=99.4         # older, structurally lower low
        bars[9]["low"]=99.7         # newer, higher local low
        rg=e.detect_range(bars)
        self.assertIsNotNone(rg)
        self.assertAlmostEqual(rg["high"],100.6)
        self.assertAlmostEqual(rg["low"],99.4)
        self.assertEqual(rg["high_swing_time"],bars[3]["time"])
        self.assertEqual(rg["low_swing_time"],bars[6]["time"])
        self.assertGreaterEqual(rg["formed_at"],bars[8]["time"]+900)

    def test_range_rejected_above_max_width(self):
        bars=[candle(i,100.0,100.0) for i in range(12)]
        bars[3]["high"]=102.0
        bars[6]["low"]=98.0
        self.assertIsNone(e.detect_range(bars))

    def test_trailing_activates_at_half_r_and_no_fixed_tp_closes_position(self):
        s=e.STATE[self.sym]
        s["position"]={"symbol":self.sym,"direction":"LONG","entry":100.0,
            "sl":90.0,"initial_sl":90.0,"opened_at":"2026-12-11T00:00:00+00:00",
            "range_high":110.0,"range_low":90.0,"last_swing_idx":-1,
            "entry_bar_time":1_800_000_000,"mfe_points":0.0,"trail_activated":False}
        m1=[
            {"time":1_800_000_000,"open":100,"high":100,"low":99,"close":100,"volume":1},
            {"time":1_800_000_060,"open":100,"high":106,"low":99,"close":105,"volume":1},
        ]
        m15=[candle(i) for i in range(12)]
        e.process(self.sym,m1,m15)
        self.assertIsNotNone(s["position"])
        self.assertTrue(s["position"]["trail_activated"])
        with e.db() as conn:
            events=[r["event"] for r in conn.execute("SELECT event FROM events")]
            trades=conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
        self.assertIn("TRAIL_ACTIVATED",events)
        self.assertEqual(trades,0)

if __name__=="__main__":
    unittest.main()
