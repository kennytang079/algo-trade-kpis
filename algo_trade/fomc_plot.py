"""Render the meeting-level Monte Carlo results as a standalone figure."""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator, PercentFormatter, StrMethodFormatter


def plot_drawdown(output: Path, strategy, initial, historic, cone, example_paths, drawdowns, report):
    label = {"always_long": "Always-long IEF baseline", "odds_change": "IEF odds-change rule"}[strategy]
    steps = range(len(cone))
    p05, p25, p50, p75, p95 = [[(x - initial) / 1_000_000 for x in series] for series in zip(*cone)]
    figure, (equity, histogram) = plt.subplots(2, 1, figsize=(10, 7.9), layout="constrained")
    figure.suptitle(f"{label}\nMonte Carlo equity cone and maximum drawdown", fontsize=16,
                    fontweight="bold", ha="left", x=0.035)
    equity.set_title(f"A. Cumulative net P&L   |   {report['closed_trades']} historical round trips used",
                     loc="left", fontsize=11, pad=28)
    equity.fill_between(steps, p05, p95, color="#dceaf6", label="5th–95th percentiles")
    equity.fill_between(steps, p25, p75, color="#a8cae4", label="25th–75th percentiles")
    for path in example_paths:
        equity.plot(steps, [(value - initial) / 1_000_000 for value in path],
                    color="#326c97", alpha=0.24, linewidth=0.7)
    equity.plot(steps, p50, color="#124e78", linewidth=2, label="Simulated median")
    equity.plot(steps, [(value - initial) / 1_000_000 for value in historic],
                color="#9d3b20", linewidth=2, marker="o", markersize=3, label="Recorded sequence")
    equity.axhline(0, color="#77838f", linewidth=0.8, linestyle=":")
    equity.legend(loc="lower left", bbox_to_anchor=(0, 1.005), fontsize=9, frameon=False, ncols=4)
    equity.set(xlabel="Matched FOMC windows", ylabel="P&L vs. starting cash (USD)", xlim=(0, len(cone) - 1))
    equity.xaxis.set_major_locator(MaxNLocator(integer=True))
    equity.yaxis.set_major_formatter(StrMethodFormatter("${x:,.0f}"))

    histogram.set_title(f"B. Worst peak-to-trough drop per simulated sequence   |   {len(drawdowns):,} resamples",
                        loc="left", fontsize=11, pad=10)
    histogram.hist([value * 100 for value in drawdowns], bins=24,
                   weights=[100 / len(drawdowns)] * len(drawdowns), color="#669ac1")
    histogram.axvline(report["observed_max_drawdown_pct"], color="#9d3b20", linewidth=2,
                      label=f"Recorded {report['observed_max_drawdown_pct']:.3f}%")
    p95_drawdown = report["bootstrap"]["p95_max_drawdown_pct"]
    histogram.axvline(p95_drawdown, color="#124e78", linewidth=1.8, linestyle="--",
                      label=f"Simulated 95th percentile {p95_drawdown:.3f}%")
    histogram.set(xlabel="Maximum drawdown (% of the running equity peak)", ylabel="Share of paths")
    histogram.xaxis.set_major_formatter(PercentFormatter(xmax=100, decimals=2))
    histogram.yaxis.set_major_formatter(PercentFormatter(xmax=100, decimals=0))
    histogram.legend(loc="upper right", frameon=False, fontsize=9)
    for axis in (equity, histogram):
        axis.spines[["top", "right"]].set_visible(False)
        axis.grid(axis="y", color="#e5e8eb", linewidth=0.6)
        axis.set_axisbelow(True)
    figure.savefig(output, dpi=165, facecolor="white")
    plt.close(figure)
