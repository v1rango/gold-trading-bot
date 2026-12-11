# Stage-2 Strategy Search — Summary & Verdict

Protocol (rounds 1-4, same for all): LiteFinance MT5-export M5 data 2023-07/08..2026-12
resampled to 15M/30M/1H; Trendo-simulated costs — commission 0.6p RT ($6/lot, verified
from a real fill), spread scenarios 0.2/0.5/1.0 pips, fill at first 5m open at/after
signal-bar close, SL-first intrabar, flat 23:55 Asia/Tehran, one position per
candidate/symbol, per-direction cooldown. News blackout not modelled (no
point-in-time historical calendar in the data; live bot filters +-15m).
IS = first 60% of span, OOS = last 40%. Full tables: stage2_candidates.md,
stage2_round2.md, stage2_round3.md, stage2_round4.md (+ JSON with all trades).

## Tested (23 predefined candidates, all reported)

Round 1: EUR30_PB, EUR15_PB, GBP30_PB, GBP15_PB, GBP30_BO
Round 2: EUR30_PB_RR20, EUR30_PB_XCF, EUR30_PB_NY, EUR15_PB_RR20, EUR_FADE,
         GBP15_PB_RR20, GBP15_PB_XCF, GBP15_PB_NY, GBP_FADE
Round 3: GBP30_PB_4H, GBP15_PB_DAY, GBP1H_PB, EUR30_PB_LOOSE, EUR15_PB_MTF, EUR30_XCF_RR20
Round 4: EUR15_BO, GBP15_BO_DAY, EUR15_OD, GBP15_OD

## Winners integrated into the live scanner (stressed 0.5p spread)

| Engine | Trades/mo | FULL PF | IS PF | OOS PF | FULL NetR |
|---|---:|---:|---:|---:|---:|
| EUR30_PB_XCF (30M pullback + GBP H1 cross-confirm) | 3.2 | 1.14 | 1.05 | 1.28 | +8.87 |
| GBP15_PB_DAY (15M BB-dip pullback + day-range filter) | 6.5 | 1.16 | 1.02 | 1.41 | +21.90 |

Replaced engines (kept in code for baseline reproducibility, no longer emitted):
EUR Asian breakout (baseline FULL PF 1.05 @0.2p but IS 0.92) and GBP Squeeze
(baseline FULL PF 0.92 @0.2p; docstring PF 1.43 not reproduced).

## Honest verdict vs agreed acceptance

- Profitability after stressed Trendo-sim costs: PASS (thin in IS: PF 1.02-1.05).
- Frequency: combined ~9.7 trades/month vs 45/month target: FAIL.
  Every high-frequency family tested (15M pullbacks ~21-27/mo, Donchian ~23-27/mo)
  was unprofitable after costs (PF 0.7-0.99). No profitable way to reach 45/mo
  was found in these families; forcing it would mean trading losing systems.
- Research budget caution: 23 candidates on one dataset already carries
  selection-bias risk. The two winners' IS margins are thin, so forward
  (paper/live-signal) monitoring is essential before trusting size.

## Round 5 (previously untested families) — all rejected

Breakout-retest (EUR PF 0.71 / GBP 0.92 @0.5p FULL), SMC sweep+FVG
(EUR IS PF 0.88 on only 41 trades; GBP PF 0.75), RSI-divergence fade
(EUR PF 0.89; GBP IS PF 0.94). None passed the FULL+IS+OOS stressed gate;
nothing from round 5 was integrated into the live scanner.
Full tables: stage2_round5.md.

## Round 6 (user's discretionary impulse-fade idea) — rejected as formalized

Formalized: 1h impulse >=2.5xATR15 on 15M, then range (span<=1.2xATR15) +
counter-close, fade to 50% impulse retracement. EUR PF 0.82 FULL @0.2p
(IS 0.68 / OOS 1.16); GBP PF 0.96 FULL (IS 1.06 / OOS 0.79). Opposite IS/OOS
signs = unstable; nothing integrated. Note the formalization's median
impulse threshold is only ~14p (EUR) / ~18p (GBP) per hour — likely far
below the discretionary eyeball definition, and the 50%-retracement target
is a guess where the original idea has no target. Full tables: stage2_round6.md.

## Recommendation

Run the two integrated engines forward and judge on live signals for 4-8 weeks.
Either relax the frequency target to quality-over-quantity (~10/mo), or fund a
genuinely new research axis (different data/timeframes/news-event dataset)
instead of more variants on the same OHLC.
