---
name: tinvest-token-and-sandbox
description: Issue T-Investments Sandbox (dev) and Real (prod) API tokens with least-privilege scopes, configure .env, and run initial sandbox verification before enabling live trading.
---

# T-Investments Token & Sandbox Setup

## 1. Account Preparation
1. Open `https://www.tbank.ru/invest/settings/api/` in a browser.
2. Keep human-in-the-loop trade confirmation settings reviewed according to your broker account policy; verify API permissions required for automated orders in sandbox first.
3. For futures/perps (`SPBFUT`, e.g. `BTCUSDperp`), ensure derivatives trading is enabled on the dedicated account.

## 2. Token Issuance (Least Privilege)
- **Dev (`sandbox`):** Create a **Sandbox** token, copy it once, and set `TINVEST_MODE=sandbox` and `TINVEST_TOKEN=...` in `.env` (never commit `.env`).
- **Prod (`live`):**
  1. Start with a **Read-only** token to verify instrument resolution, candle fetch, and portfolio state.
  2. For automated execution, issue a token scoped **only to a single dedicated brokerage account** (never all accounts) with the minimum required trading scope, and record `TINVEST_ACCOUNT_ID`.
  3. Require explicit human approval before setting `TINVEST_MODE=live` and `TINVEST_CONFIRM_LIVE=true`.

## 3. Verification Before Live
1. Run one-shot check in sandbox:
   ```powershell
   .\.venv\Scripts\python.exe -m t_invest_bot.cli --mode sandbox --strategy b4_34_none --ticker BTCUSDperp --class-code SPBFUT --leverage 2.5 --once
   ```
2. Confirm instrument resolution, chunked candle fetch, account state, `TradingStatus`, and schedule profile (`spb_crypto` or `moex_forts`).
3. Only switch to `TINVEST_MODE=live` with `TINVEST_CONFIRM_LIVE=true` and `TINVEST_STATE_DIR=/app/state` after sandbox verification passes.
