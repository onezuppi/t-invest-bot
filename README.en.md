# t-invest-bot

[Русский](README.md) | **English**

An algorithmic trading bot for **T-Investments** (formerly Tinkoff Investments), built on the official `t-tech-investments` SDK. It runs one strategy on one instrument in `paper`, `sandbox`, or `live` mode.

> **Risk warning.** This is a personal project, not investment advice. It can place real orders with leverage, and you can lose more than you expect. Past and simulated results do not predict future results. The software comes with no warranty (see [LICENSE](LICENSE)). The project is not affiliated with T-Bank.

## Strategies

| Name | Status | Summary |
|---|---|---|
| `b4_34_none` | Working | Morning range breakout (07:00-09:00 MSK) plus 23/72-day trend following |
| `tsmom_b237` | Research | 22/62-day trend following with a carry hurdle |
| `stub` | Smoke tests | Never emits a signal |

"Working" means that the author runs the strategy, not that it is proven to be profitable. Read [experiments/README.en.md](experiments/README.en.md) before you trust any number: the strong 90-day result does not hold over six years.

Your own strategy: subclass `Strategy` and pass `--strategy my_pkg.my_module:MyStrategy`. `--leverage` is passed only to the built-in strategies. For a custom strategy it only raises the risk cap, so apply leverage in your own weights.

## Install

Python 3.11 or newer.

```bash
pip install -e .                                        # paper mode and emulator
pip install --no-deps -r requirements-tinvest.txt       # official SDK, hash-pinned
pip install "t-tech-investments==1.55.1"                # SDK dependencies from PyPI
```

The SDK is published on the T-Bank index only. Do not install it with `--extra-index-url`: pip would then also accept a package with the same name from PyPI.

The T-Bank index uses a certificate issued by the Russian Trusted Root CA. If pip reports a TLS error, point it to a CA bundle that contains `certs/russian_trusted_root_ca.pem` (`PIP_CERT`). For the gRPC API use `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH`. This avoids adding the CA to the system trust store.

## Run

The CLI reads flags and `TINVEST_*` environment variables. **It does not load `.env` by itself.** Docker Compose does. See [.env.example](.env.example) for all variables.

### Paper

```bash
python -m t_invest_bot.cli --mode paper --strategy stub --ticker SBER --no-schedule-guard --once
```

Paper mode uses flat synthetic prices and no market data. It checks the wiring only, and the built-in strategies do not trade in it. Use the emulator to test a strategy.

### Emulator

```bash
python -m t_invest_bot.emulator --csv candles_1h.csv --strategy b4_34_none --leverage 1.0 --days 90
```

The CSV needs the columns `timestamp,open,high,low,close,volume` and enough history for warm-up (1776 bars before the window for `b4_34_none`). A signal from bar `t` fills at the open of bar `t+1`. The emulator does not model overnight fees or the daily-loss kill-switch. It trades only when the strategy changes its target, while the live bot also corrects drift of 2% of equity or more, so live trading makes more small orders.

### Sandbox

```bash
export TINVEST_TOKEN=...   # sandbox token
python -m t_invest_bot.cli --mode sandbox --strategy b4_34_none --ticker BTCUSDperp --class-code SPBFUT --once
```

If the token has no sandbox account, the bot opens one. A new account has no money, so the bot does not trade until you fund it with the SDK method `sandbox_pay_in`.

### Live

Live mode starts only with an explicit confirmation, an account ID, a ticker, a class code, a strategy, and a state directory. Futures also need `TINVEST_CONFIRM_MARGIN_TRADE=true`.

1. Use a **dedicated brokerage account** and a token limited to it.
2. Fill `.env` from `.env.example`, with `TINVEST_MODE=live` and `TINVEST_CONFIRM_LIVE=true`.
3. Create the state directory. On Linux the container user (uid 10001) must own it: `mkdir -p state && sudo chown 10001:10001 state`.
4. Create the state file once: `docker compose run --rm t-invest-bot --init-state`.
5. Start the bot: `docker compose up -d --build`.

`deploy.ps1 -Server user@host` builds the image locally, ships it with `.env` over SSH, and starts it on a server.

The state file is bound to the strategy settings. If you change leverage or risk settings, live mode refuses to start with the old file. Check that no order is pending and the kill-switch is off, then move the file away and repeat step 4.

## Kill-switch

The kill-switch triggers when the **whole account** loses `TINVEST_MAX_DAILY_LOSS` (default 5%) in a day.

- It cancels all orders and closes the full position **in the configured instrument** with market orders. This includes orders and lots that you added by hand.
- It does not touch other instruments on the account.
- It stays on after a restart. While it is on, the bot closes any new position in the instrument.
- It cannot close a position while the exchange is closed or the API is down. It tries again on every step until the position is closed. If the fate of an order is unknown, it first waits at least 30 seconds and asks the broker again, to avoid closing twice.
- It does not protect against price gaps. The bot does not place stop orders on the exchange.

To turn it off, stop the bot, make sure the instrument has no position or orders, and run the CLI with the same settings and `--reset-kill-switch`. After a reset the bot does not re-enter the old position. It waits until the strategy changes its target, which can take days.

In live mode, an order that the exchange rejects or cancels without a fill also stops new orders until you run `--reset-kill-switch`. The kill-switch itself keeps working.

## Development

```bash
pip install -e ".[dev]"
python -m unittest discover -s tests
```

Install the SDK first, because some broker tests import it. No test uses the network.

## License

[MIT](LICENSE)
