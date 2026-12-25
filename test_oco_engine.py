"""Compatibility entrypoint: the legacy M5/8 tests were replaced by M15/N12 strategy tests."""
from test_neptune_m15_strategy import NeptuneM15StrategyTests

if __name__ == "__main__":
    import unittest
    unittest.main()
