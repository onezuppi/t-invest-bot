---
name: tinvest-deploy
description: Build and verify t-invest-bot locally in Docker, then ship the prebuilt image to a target VPS and start it with docker compose / docker-compose. Use when deploying or updating the trading bot on a server.
---

# T-Invest Bot Docker Deploy

## Prerequisites
- Local Docker daemon running.
- `.env` populated from `.env.example` (`TINVEST_TOKEN`, `TINVEST_ACCOUNT_ID`, `TINVEST_MODE`, `TINVEST_STRATEGY`, `TINVEST_TICKER`, `TINVEST_CLASS_CODE`, `TINVEST_LEVERAGE`, `TINVEST_CONFIRM_LIVE`).
- Target server SSH access (`user@host`) via key-only auth.

## Workflow
1. Run unit tests first:
   ```powershell
   .\.venv\Scripts\python.exe -m unittest discover -s tests -v
   ```
2. Build, smoke-test locally, export, upload, and start on target server:
   ```powershell
   .\deploy.ps1 -Server <user>@<host>
   ```
   (Or set `DEPLOY_SERVER=<user>@<host>` and run `.\deploy.ps1`.)
3. Verify on the target server:
   - Container is `Up` and healthy (`docker ps` / `heartbeat` file updated within 180s).
   - No errors in `docker logs --tail 50 t-invest-bot`.
   - Memory usage stays within `256m` (`docker stats --no-stream t-invest-bot`).

## Rules
- Always test a new configuration in `TINVEST_MODE=sandbox` before switching to `live`.
- For first-time `live` deploy into an empty `state/` directory, `deploy.ps1` runs a one-time `--init-state` container command to initialize state/heartbeat without trading, then starts the persistent container.
- Never commit `.env`, `state/`, or raw logs.
