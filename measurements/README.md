# Raw measurement rows (committed)

One file per live measurement, cited by the doc that analyses it. Kept here, not in
`e2e/artifacts/`, because every e2e run deletes that directory at start (12-14: six failed live
turns could not be rebuilt for the token-budget A/B because of it).

- `live-lane-probe-2026-12-14.jsonl` — 180 rows, envelope/2 baseline + v3 (docs/LIVE-LANE-MEASUREMENT.md)
- `envelope-v2-v3-ab-2026-12-14.jsonl` — paired A/B (docs/ENVELOPE-V3-AB.md); same bytes as the probe file
- `token-budget-ab-2026-12-14.jsonl` — 92 rows, max_tokens 1500 vs 2500 vs prompt arms (docs/TOKEN-BUDGET-AB.md)
- `live45-attempt2-2026-12-14.log` — 45-hand live run at 758a754 (false STATE verdict, docs/STATE-REPLAY-PARITY.md)
- `live45-attempt4-2026-12-14.log` — 45-hand live run at f71aca1 (pp-verify log-window miss)
