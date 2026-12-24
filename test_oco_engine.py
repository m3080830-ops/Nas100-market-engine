import tempfile
import unittest
from pathlib import Path

import oco_engine as e


def bars(n=20, hi=101.0, lo=99.0):
    out=[]
    for i in range(n):
        out.append({"time": 1_800_000_000+i*300, "open":100.0,
                    "high":hi, "low":lo, "close":100.0, "volume":1.0})
    out[2]["high"]=102.0
    out[6]["low"]=98.0
    return out


class OcoRangeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        e.DB_PATH = str(Path(self.tmp.name) / "test.sqlite3")
        e.init_db()
        self.sym = "NAS100_USDT"
        e.STATE[self.sym].update({
            "m1": [], "m5": [], "range": None, "oco": None, "position": None,
            "last_m1": None, "last_m5": None, "last_range_key": None,
            "health": "OK", "last_error": None,
        })

    def tearDown(self):
        e.STATE[self.sym].update({
            "m1": [], "m5": [], "range": None, "oco": None, "position": None,
            "last_m1": None, "last_m5": None, "last_range_key": None,
            "health": "STARTING", "last_error": None,
        })
        self.tmp.cleanup()

    def events(self):
        with e.connection() as conn:
            return [r["event"] for r in conn.execute("SELECT event FROM events")]

    def test_pivot_requires_right_closed_bars(self):
        data=bars()
        self.assertNotIn(("H",2,102.0), e.pivots(data[:4],2,2))
        self.assertIn(("H",2,102.0), e.pivots(data[:5],2,2))

    def test_range_uses_eight_bars_after_pivot_confirmation(self):
        data=bars()
        rg=e.detect_range(data)
        self.assertIsNotNone(rg)
        self.assertEqual(rg["formed_at"], data[16]["time"] + 300)
        self.assertAlmostEqual(rg["high"],101.0)
        self.assertAlmostEqual(rg["low"],99.0)

    def test_rejects_range_below_point_three_percent(self):
        data=bars(hi=100.1,lo=99.9)
        self.assertIsNone(e.detect_range(data))

    def test_midpoint_touch_arms_but_does_not_fill_on_same_candle(self):
        s=e.STATE[self.sym]; m5=bars(); rg=e.detect_range(m5)
        s.update({"range":rg,"last_range_key":rg["key"]})
        m1=[{"time":rg["formed_at"],"open":rg["mid"],"high":rg["high"],"low":rg["low"],
             "close":rg["mid"],"volume":1.0}]
        e.process(self.sym,m1,m5)
        self.assertIsNotNone(s["oco"]); self.assertIsNone(s["position"])
        m1.append({"time":rg["formed_at"]+60,"open":rg["mid"],"high":rg["high"]+1,
                   "low":rg["mid"]+0.1,"close":rg["high"],"volume":1.0})
        e.process(self.sym,m1,m5)
        self.assertEqual(s["position"]["direction"],"LONG")

    def test_reject_before_midpoint_resets_range(self):
        s=e.STATE[self.sym]
        rg={"key":"reject-me","high":110.0,"low":90.0,"mid":100.0,
            "formed_at":1000,"status":"WAIT_MIDPOINT"}
        m5=bars()
        s.update({"range":rg,"last_range_key":e.detect_range(m5)["key"]})
        m1=[{"time":1000,"open":105,"high":111,"low":103,"close":109,"volume":1}]
        e.process(self.sym,m1,m5)
        self.assertIsNone(s["range"]); self.assertIsNone(s["oco"])
        self.assertIn("REJECT_BEFORE_MIDPOINT",self.events())

    def test_ambiguous_dual_boundary_resets_cycle(self):
        s=e.STATE[self.sym]
        rg={"key":"ambiguous","high":110.0,"low":90.0,"mid":100.0,"status":"ARMED"}
        s.update({"range":rg,"oco":{"buy_stop":110.0,"sell_stop":90.0,"armed_at":1000}})
        m1=[{"time":1060,"open":100,"high":111,"low":89,"close":101,"volume":1}]
        e.process(self.sym,m1,bars())
        self.assertIsNone(s["range"]); self.assertIsNone(s["oco"])
        self.assertIn("AMBIGUOUS_DUAL_BOUNDARY_BAR",self.events())

    def test_swing_trailing_moves_long_stop_only_up(self):
        m1=[]
        lows=[100,99,98,95,98,99,100]
        for i,low in enumerate(lows):
            m1.append({"time":i*60,"open":100,"high":101+i*0.1,
                       "low":low,"close":100,"volume":1})
        pos={"symbol":self.sym,"direction":"LONG","sl":90.0,"last_swing_idx":-1}
        e.swing_trailing(m1,pos)
        self.assertEqual(pos["sl"],95.0)
        pos["sl"]=96.0
        e.swing_trailing(m1,pos)
        self.assertEqual(pos["sl"],96.0)

    def test_paper_exit_sl_records_trade(self):
        s=e.STATE[self.sym]
        s["position"]={"symbol":self.sym,"direction":"LONG","entry":110.0,"sl":100.0,
            "initial_sl":100.0,"opened_at":"2026-11-01T00:00:00+00:00",
            "range_high":120.0,"range_low":90.0,"last_swing_idx":-1,"entry_bar_time":1000}
        m1=[
            {"time":1000,"open":110,"high":111,"low":109,"close":110,"volume":1},
            {"time":1060,"open":105,"high":106,"low":99,"close":101,"volume":1},
        ]
        e.process(self.sym,m1,bars())
        self.assertIsNone(s["position"])
        with e.connection() as conn:
            trade=conn.execute("SELECT * FROM trades").fetchone()
        self.assertIsNotNone(trade)
        self.assertEqual(trade["exit_reason"],"SL")
        self.assertEqual(trade["pnl_points"],-10.0)

    def test_outside_candle_is_not_used_as_two_ordered_pivots(self):
        data=bars(); data[8]["high"]=110.0; data[8]["low"]=90.0
        self.assertFalse(any(i==8 for _,i,_ in e.pivots(data,2,2)))


if __name__=="__main__":
    unittest.main()
