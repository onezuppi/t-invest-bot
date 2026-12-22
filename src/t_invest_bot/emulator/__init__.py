"""Real-time bar-by-bar emulator package exports."""

from t_invest_bot.emulator.cli import main
from t_invest_bot.emulator.data import load_bars_from_csv
from t_invest_bot.emulator.runner import EmulationEvent, EmulationReport, run_emulation

__all__ = ["EmulationEvent", "EmulationReport", "load_bars_from_csv", "main", "run_emulation"]
