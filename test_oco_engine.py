import unittest
from oco_engine import pivots, detect_range

def bars(n=20, hi=101.0, lo=99.0):
    out=[]
    for i in range(n):
        out.append({"time": 1_800_000_000+i*300, "open":100.0,
                    "high":hi, "low":lo, "close":100.0, "volume":1.0})
    out[2]["high"]=102.0
    out[6]["low"]=98.0
    return out

class OcoRangeTests(unittest.TestCase):
    def test_pivot_requires_right_closed_bars(self):
        data=bars()
        self.assertNotIn(("H",2,102.0), pivots(data[:4],2,2))
        self.assertIn(("H",2,102.0), pivots(data[:5],2,2))

    def test_range_uses_eight_bars_after_pivot_confirmation(self):
        data=bars()
        rg=detect_range(data)
        self.assertIsNotNone(rg)
        self.assertEqual(rg["formed_at"], data[16]["time"])
        self.assertAlmostEqual(rg["high"],101.0)
        self.assertAlmostEqual(rg["low"],99.0)

    def test_rejects_range_below_point_three_percent(self):
        data=bars(hi=100.1,lo=99.9)
        self.assertIsNone(detect_range(data))

if __name__=="__main__":
    unittest.main()
