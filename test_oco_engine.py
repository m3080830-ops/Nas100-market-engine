import unittest
from oco_engine import pivots, detect_range, process, STATE, init_db

def bars(n=20, hi=101.0, lo=99.0):
    out=[]
    for i in range(n):
        out.append({"time": 1_800_000_000+i*300, "open":100.0,
                    "high":hi, "low":lo, "close":100.0, "volume":1.0})
    out[2]["high"]=102.0
    out[6]["low"]=98.0
    return out

class OcoRangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
    def test_pivot_requires_right_closed_bars(self):
        data=bars()
        self.assertNotIn(("H",2,102.0), pivots(data[:4],2,2))
        self.assertIn(("H",2,102.0), pivots(data[:5],2,2))

    def test_range_uses_eight_bars_after_pivot_confirmation(self):
        data=bars()
        rg=detect_range(data)
        self.assertIsNotNone(rg)
        self.assertEqual(rg["formed_at"], data[16]["time"] + 300)
        self.assertAlmostEqual(rg["high"],101.0)
        self.assertAlmostEqual(rg["low"],99.0)

    def test_rejects_range_below_point_three_percent(self):
        data=bars(hi=100.1,lo=99.9)
        self.assertIsNone(detect_range(data))


    def test_midpoint_touch_cannot_fill_oco_on_same_candle(self):
        sym="NAS100_USDT"
        s=STATE[sym]
        m5=bars()
        rg=detect_range(m5)
        self.assertIsNotNone(rg)
        s.update({"m1":[],"m5":[],"range":rg,"oco":None,"position":None,
                  "last_range_key":rg["key"]})
        # The candle closes exactly when the range is confirmed and touches both boundaries.
        m1=[{"time":rg["formed_at"],"open":rg["mid"],"high":rg["high"],"low":rg["low"],
             "close":rg["mid"],"volume":1.0}]
        process(sym,m1,m5)
        self.assertIsNotNone(s["oco"])
        self.assertIsNone(s["position"])
        # The next closed M1 candle can fill the previously armed stop.
        m1.append({"time":rg["formed_at"]+60,"open":rg["mid"],"high":rg["high"]+1,
                   "low":rg["mid"]+0.1,"close":rg["high"],"volume":1.0})
        process(sym,m1,m5)
        self.assertEqual(s["position"]["direction"],"LONG")
        s.update({"m1":[],"m5":[],"range":None,"oco":None,"position":None,"last_range_key":None})

    def test_outside_candle_is_not_used_as_two_ordered_pivots(self):
        data=bars()
        data[8]["high"]=110.0
        data[8]["low"]=90.0
        self.assertFalse(any(i==8 for _,i,_ in pivots(data,2,2)))

if __name__=="__main__":
    unittest.main()
