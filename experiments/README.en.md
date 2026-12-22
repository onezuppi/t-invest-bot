# Experiment Results

[Русский](README.md) | **English**

Emulator runs in [results.jsonl](results.jsonl). A signal from bar `t` fills at the open of bar `t+1` with a 4 bps half-spread. Each record contains the SHA-256 of its input CSV. The CSV files are not published.

## Read this first

The records cover one favourable 90-day window (2026-09-17 to 2026-12-16). They are not evidence of a lasting edge:

- **The long history is much worse.** On hourly BTCUSDT candles for 2021-2026, `b4_34_none` with the 2.5x live settings returned about **+13.8% in total with a 54.6% maximum drawdown**. This run included a 5.07 bps overnight fee. The years 2021, 2023, and 2025 were negative. It used a separate research script that is not in this repository.
- **The data is not out-of-sample.** The strategies were developed on the same SPB data.
- **Costs are incomplete.** The records do not include overnight fees, broker commission, or the small drift-correction orders of the live bot.
- **The kill-switch is not modelled.** With the default 5% daily-loss limit and no manual reset, the 2.5x run drops from +75.63% to +35.19%: the bot stops on 2026-11-23.

## Append a run

```bash
python -m t_invest_bot.emulator --csv <1h.csv> --strategy b4_34_none --leverage 2.5 --days 90 --summary-out experiments/results.jsonl --verdict "notes"
```
