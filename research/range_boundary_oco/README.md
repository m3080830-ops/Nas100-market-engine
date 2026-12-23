# Range-boundary OCO research

Isolated research experiment on this branch only. No production files or the `main` branch are changed.

## Model

- Reuses the original Range B detector: confirmed alternating M5 pivots (2+2), then 8 fully closed M5 consolidation candles; minimum range width 0.3%.
- Preserves the original midpoint-touch event as the setup trigger.
- Only after the midpoint candle closes, arms two opposing stop orders: buy-stop at range high and sell-stop at range low.
- First boundary fill cancels the opposite order (OCO).
- Initial stop uses the opposite range boundary and the original midpoint-based 0.05% buffer.
- Keeps +1R break-even and confirmed M1 swing trailing (3 left / 3 right).
- One MNQ contract approximation: $2/point, $0.62 commission per side, one tick slippage per side.

## Input data

The exact fixed sample used for the comparison is the NQ=F M1 CSV from BTC Market Engine Actions artifact 17522865354, corresponding to 2026-12-11 05:09 UTC through 2026-12-18 10:53 UTC (7,178 bars). Place it at:

`research/range_boundary_oco/data/nq_1m_7d.csv`

The CSV is not duplicated in this branch. The results in `report.json` were generated locally from that exact artifact sample. To reproduce, retrieve artifact 17522865354 from BTC Market Engine workflow run 50999639827 and place the CSV at the path above.

## Important interpretation

The count of detected range candidates is expected to remain unchanged because range detection is untouched. The count of executed trades can differ: the new one-position OCO cycle has a different lifetime from the original two-leg hedge cycle, so it can block or allow later range setups at different times. This is measured, not hidden.

This is a historical OHLC simulation, not broker execution evidence. Same-minute touches of both OCO boundaries are marked ambiguous rather than assigning an invented intrabar order. Live OCO atomicity and actual broker stop-market fills still need broker-specific validation.
