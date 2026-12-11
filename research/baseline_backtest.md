# Baseline Backtest — Current Engines (Trendo-Simulated Costs)

- Generated: 2026-12-11T14:07:13.359120+00:00
- EUR data: 2023-08-01 16:30:00 .. 2026-12-08 18:45:00 (250000 M5 bars, LiteFinance MT5 export)
- GBP data: 2023-07-31 07:55:00 .. 2026-12-08 18:40:00 (250000 M5 bars, LiteFinance MT5 export)
- Costs: commission 0.6 pips ($6/lot RT); spread scenarios 0.2/0.5/1.0 pips; entry at next-5m open +/- spread; SL-first intrabar; flat 23:55 Tehran; one position/symbol.
- News blackout NOT modelled in backtest (no point-in-time calendar); live bot filters +-15m.
- IS = first 60% of time span, OOS = last 40%. Net USD shown at 0.01 lot ($0.10/pip).

## EUR/USD

| Spread | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | LossStreak | Net$@0.01 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.2 | FULL | 242 | 6.12 | 42.6 | +6.76 | +0.028 | 1.05 | 17.53 | 7 | +17.09 |
| 0.2 | IS | 131 | 5.52 | 38.9 | -7.07 | -0.054 | 0.92 | 17.53 | 7 | -1.31 |
| 0.2 | OOS | 111 | 7.02 | 46.8 | +13.83 | +0.125 | 1.23 | 11.17 | 6 | +18.40 |
| 0.5 | FULL | 242 | 6.12 | 41.7 | -1.14 | -0.005 | 0.99 | 22.08 | 7 | +7.33 |
| 0.5 | IS | 131 | 5.52 | 37.4 | -13.37 | -0.102 | 0.84 | 22.08 | 7 | -9.45 |
| 0.5 | OOS | 111 | 7.02 | 46.8 | +12.23 | +0.110 | 1.2 | 11.68 | 6 | +16.78 |
| 1.0 | FULL | 242 | 6.12 | 40.5 | -14.43 | -0.060 | 0.9 | 28.4 | 7 | -12.14 |
| 1.0 | IS | 131 | 5.52 | 35.1 | -22.82 | -0.174 | 0.74 | 28.4 | 7 | -24.63 |
| 1.0 | OOS | 111 | 7.02 | 46.8 | +8.40 | +0.076 | 1.14 | 12.46 | 6 | +12.49 |

## GBP/USD

| Spread | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | LossStreak | Net$@0.01 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.2 | FULL | 278 | 7.03 | 42.4 | -11.62 | -0.042 | 0.92 | 27.07 | 10 | -22.86 |
| 0.2 | IS | 179 | 7.54 | 40.2 | -12.06 | -0.067 | 0.88 | 27.07 | 10 | -22.46 |
| 0.2 | OOS | 99 | 6.26 | 46.5 | +0.44 | +0.004 | 1.01 | 13.51 | 7 | -0.40 |
| 0.5 | FULL | 278 | 7.03 | 42.1 | -14.75 | -0.053 | 0.9 | 27.31 | 10 | -29.46 |
| 0.5 | IS | 179 | 7.54 | 39.7 | -13.59 | -0.076 | 0.86 | 27.31 | 10 | -25.70 |
| 0.5 | OOS | 99 | 6.26 | 46.5 | -1.16 | -0.012 | 0.98 | 14.48 | 7 | -3.76 |
| 1.0 | FULL | 278 | 7.03 | 41.4 | -18.72 | -0.067 | 0.88 | 27.69 | 10 | -38.08 |
| 1.0 | IS | 179 | 7.54 | 39.1 | -16.22 | -0.091 | 0.84 | 27.69 | 10 | -31.47 |
| 1.0 | OOS | 99 | 6.26 | 45.5 | -2.50 | -0.025 | 0.95 | 14.79 | 7 | -6.61 |

## Combined (base spread 0.2 pips)

- Total trades: **520** (13.1/month over FULL span)
- Acceptance target (agreed): >= 45 trades/month combined, profitable after Trendo-sim costs at 0.01 lot.

## Baseline Verdict

- Frequency: 13.1/month combined vs 45/month target -> FAIL
- EUR/USD (0.2p): FULL PF 1.05, IS PF 0.92, OOS PF 1.23 -> marginal/unstable across regimes
- GBP/USD (0.2p): FULL PF 0.92, IS PF 0.88, OOS PF 1.01 -> not profitable; docstring PF 1.43 NOT reproduced on this data
- Conclusion: current engines do not meet acceptance. Stage 2 = new strategy search (target: combined >=45 trades/month, OOS-profitable under stressed Trendo-sim costs).
