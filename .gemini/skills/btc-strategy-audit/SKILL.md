---
name: btc-strategy-audit
description: Audit quantitative BTC trading strategies for look-ahead bias, data leakage, execution alignment, leverage safety, and bar-by-bar emulator parity before production deployment.
---

# BTC Strategy Audit & Validation

## Leakage & Execution Checklist
1. **Strict split hygiene:** Select parameters on `S1+S2` only; keep `S3` as a single-use holdout.
2. **Causal signal alignment:** Map daily/external signals by exact UTC availability timestamp via `merge_asof(..., direction="backward")`, never by calendar date.
3. **1m execution alignment:** Verify `1h` lag correlation peaks at `0h` and freeze weights when `1m` fills are missing instead of falling back to `0`-delay opens.
4. **Ablation & permutation:** Compare AI-gated strategies against `gate_source="none"` and block-permuted cache dates to verify the gate adds out-of-sample value.

## Leverage & Production Parity
1. Keep leveraged historical `MaxDD` within `-25%..-30%` to maintain margin-call headroom across overnight/weekend gaps.
2. Verify exact bar-by-bar parity through `t_invest_bot.emulator` and record clean metrics:
   ```powershell
   .\.venv\Scripts\python.exe -m t_invest_bot.emulator --csv <1h_candles.csv> --strategy <name> --leverage <lev> --days 90 --summary-out experiments/results.jsonl --verdict "<note>"
   ```
3. Confirm `python -m unittest discover -s tests -v` passes (including `test_repo_hygiene.py`).
