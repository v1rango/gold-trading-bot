# Stage-2 Round-6: User Impulse-Fade Idea (Trendo-Simulated)

Formalized: 1h impulse >=2.5xATR15 on 15M, then range (span<=1.2xATR15) + counter close, fade to 50% impulse retracement. SL beyond impulse extreme (+5p EUR/+8p GBP), risk<=30p.
Median ATR15: EUR 5.5p, GBP 7.0p (=> typical impulse threshold ~14p EUR / ~18p GBP per hour).
Same costs/protocol as rounds 1-5. ALL results reported.

| Candidate | Spread | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | Net$@0.01 |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| EUR15_IMPF | 0.2 | FULL | 254 | 6.33 | 40.6 | -29.54 | -0.116 | 0.82 | 41.02 | -17.66 |
| EUR15_IMPF | 0.2 | IS | 169 | 7.01 | 36.1 | -37.24 | -0.220 | 0.68 | 39.88 | -23.68 |
| EUR15_IMPF | 0.2 | OOS | 85 | 5.29 | 49.4 | +7.70 | +0.091 | 1.16 | 13.93 | +6.02 |
| EUR15_IMPF | 0.5 | FULL | 254 | 6.33 | 40.2 | -36.64 | -0.144 | 0.78 | 46.04 | -24.54 |
| EUR15_IMPF | 0.5 | IS | 169 | 7.01 | 35.5 | -42.17 | -0.250 | 0.64 | 44.48 | -29.27 |
| EUR15_IMPF | 0.5 | OOS | 85 | 5.29 | 49.4 | +5.53 | +0.065 | 1.12 | 14.41 | +4.73 |
| EUR15_IMPF | 1.0 | FULL | 254 | 6.33 | 38.6 | -53.38 | -0.210 | 0.68 | 57.05 | -37.97 |
| EUR15_IMPF | 1.0 | IS | 169 | 7.01 | 33.7 | -53.04 | -0.314 | 0.55 | 53.04 | -39.26 |
| EUR15_IMPF | 1.0 | OOS | 85 | 5.29 | 48.2 | -0.34 | -0.004 | 0.99 | 15.13 | +1.29 |
| GBP15_IMPF | 0.2 | FULL | 244 | 6.07 | 44.7 | -4.91 | -0.020 | 0.96 | 22.89 | -1.60 |
| GBP15_IMPF | 0.2 | IS | 162 | 6.72 | 46.3 | +5.67 | +0.035 | 1.06 | 13.76 | +9.57 |
| GBP15_IMPF | 0.2 | OOS | 82 | 5.1 | 41.5 | -10.57 | -0.129 | 0.79 | 12.99 | -11.17 |
| GBP15_IMPF | 0.5 | FULL | 244 | 6.07 | 44.7 | -8.07 | -0.033 | 0.94 | 25.26 | -5.71 |
| GBP15_IMPF | 0.5 | IS | 162 | 6.72 | 46.3 | +3.51 | +0.022 | 1.04 | 15.02 | +6.69 |
| GBP15_IMPF | 0.5 | OOS | 82 | 5.1 | 41.5 | -11.58 | -0.141 | 0.77 | 13.47 | -12.40 |
| GBP15_IMPF | 1.0 | FULL | 244 | 6.07 | 43.9 | -16.50 | -0.068 | 0.88 | 32.47 | -16.07 |
| GBP15_IMPF | 1.0 | IS | 162 | 6.72 | 45.1 | -3.34 | -0.021 | 0.96 | 20.47 | -1.63 |
| GBP15_IMPF | 1.0 | OOS | 82 | 5.1 | 41.5 | -13.16 | -0.160 | 0.73 | 14.22 | -14.45 |
