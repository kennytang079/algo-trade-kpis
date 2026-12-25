"""Paste into QuantConnect Algorithm Lab as main.py and run as a backtest."""

from AlgorithmImports import QCAlgorithm, QuoteBar, Resolution
from collections import Counter, namedtuple
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import re


# Existing 2024–2026 replay: cutoff IEF open, frozen signal, always-long share P&L at 2 bps.
MEETINGS = {
    "2024-09-18": ("98.720000", True, "13.048200"),
    "2024-12-18": ("93.480100", False, "-45.230700"),
    "2025-05-07": ("94.945000", False, "9.199400"),
    "2025-06-18": ("94.690000", False, "-14.285700"),
    "2025-09-17": ("97.085000", False, "18.032584"),
    "2025-10-29": ("97.445000", False, "-19.894400"),
    "2025-12-10": ("96.275000", True, "-12.859002"),
    "2026-01-28": ("95.820000", False, "-12.331100"),
    "2026-03-18": ("96.015000", False, "4.158000"),
    "2026-04-29": ("94.915000", False, "-8.764606"),
    "2026-06-17": ("94.555000", False, "-22.788198"),
    "2026-07-29": ("93.235000", False, "7.768300"),
    "2026-09-16": ("91.155000", False, "-5.645200"),
    "2026-10-28": ("90.925000", False, "-9.135500"),
    "2026-12-09": ("91.235000", False, "-4.648600"),
}
EXPIRIES = ((7, 21), (22, 42))
MONEYNESS = ("ATM", "ITM", "OTM")
CANDIDATES = tuple(f"{low}-{high}D {strike}" for low, high in EXPIRIES for strike in MONEYNESS)
FEE_PER_SIDE = Decimal("0.65")
PREMIUM_CAP = Decimal(500)
MULTIPLIER = 100
OPTION_SYMBOL = re.compile(r"IEF(\d{6})C(\d{8})")
Contract = namedtuple("Contract", "symbol expiry strike")
Quote = namedtuple("Quote", "bid ask bid_size ask_size")
Trade = namedtuple("Trade", "status debit pnl stress_pnl")


def select_contracts(symbols, day, spot):
    contracts = []
    for symbol in symbols:
        match = OPTION_SYMBOL.fullmatch(str(symbol.value).replace(" ", ""))
        if match:
            expiry = datetime.strptime("20" + match[1], "%Y%m%d").date()
            contracts.append(Contract(symbol, expiry, Decimal(match[2]) / 1000))
    selections = {}
    for low, high in EXPIRIES:
        eligible = [item for item in contracts if low <= (item.expiry - day).days <= high]
        if not eligible:
            continue
        front = min(item.expiry for item in eligible)
        strikes = sorted((item for item in eligible if item.expiry == front), key=lambda item: item.strike)
        atm = min(strikes, key=lambda item: (abs(item.strike - spot), item.strike))
        selections[f"{low}-{high}D ATM"] = atm
        itm = [item for item in strikes if item.strike < spot and item != atm]
        otm = [item for item in strikes if item.strike > spot and item != atm]
        if itm:
            selections[f"{low}-{high}D ITM"] = itm[-1]
        if otm:
            selections[f"{low}-{high}D OTM"] = otm[0]
    return selections


def quote_at_close(bar):
    if bar is None or bar.is_fill_forward or bar.bid is None or bar.ask is None:
        return None
    quote = Quote(Decimal(str(bar.bid.close)), Decimal(str(bar.ask.close)),
                  int(bar.last_bid_size), int(bar.last_ask_size))
    if not 0 < quote.bid <= quote.ask or min(quote.bid_size, quote.ask_size) <= 0:
        return None
    return quote


def simulate_trade(entry, exit_quote):
    if entry is None:
        return Trade("missing_entry", None, None, None)
    per_contract = entry.ask * MULTIPLIER + FEE_PER_SIDE * 2
    size = min(entry.ask_size, int(PREMIUM_CAP // per_contract))
    if not size:
        return Trade("over_budget", Decimal(0), Decimal(0), Decimal(0))
    debit = size * (entry.ask * MULTIPLIER + FEE_PER_SIDE)
    if exit_quote is None or exit_quote.bid_size < size:
        return Trade("unresolved_exit", debit, None, None)
    pnl = size * (exit_quote.bid * MULTIPLIER - FEE_PER_SIDE) - debit
    # Stress the same fills with an extra $0.01 per premium unit on each side.
    stress = pnl - size * Decimal("0.02") * MULTIPLIER
    return Trade("closed", debit, pnl, stress)


def paired_summary(observations, days):
    comparison = [day for day in days if all(observations.get(day, {}).get(
        label, Trade("missing_contract", None, None, None)).pnl is not None for label in CANDIDATES)]
    ranking = []
    for label in CANDIDATES:
        rows = [observations[day][label] for day in comparison]
        balance = peak = Decimal(100_000)
        drawdown = Decimal(0)
        for trade in rows:
            balance += trade.pnl
            peak = max(peak, balance)
            drawdown = max(drawdown, (peak - balance) / peak)
        debit = sum(trade.debit for trade in rows)
        net = sum(trade.pnl for trade in rows)
        ranking.append((label, net, sum(trade.stress_pnl for trade in rows),
                        net / debit * 100 if debit else None, drawdown * 100))
    return comparison, sorted(ranking, key=lambda row: (-row[1], row[0])) if comparison else []


class IefFomcOptionQuoteStudy(QCAlgorithm):
    def initialize(self):
        if self.live_mode:
            raise RuntimeError("The IEF option study is a historical simulation")
        self.set_start_date(2024, 9, 18)
        self.set_end_date(2026, 12, 9)
        self.set_time_zone("America/New_York")
        self.set_cash(100_000)
        self.ief = self.add_equity("IEF", Resolution.MINUTE, fill_forward=False).symbol
        self.selected = {}
        self.observations = {}
        self.schedule.on(self.date_rules.every_day(self.ief), self.time_rules.at(13, 0), self.select_for_day)
        self.schedule.on(self.date_rules.every_day(self.ief), self.time_rules.at(14, 31), self.score_day)

    def select_for_day(self):
        day = self.time.date().isoformat()
        if day not in MEETINGS:
            return
        spot = Decimal(MEETINGS[day][0])
        # The contract file for this session supplies listings as of this event.
        symbols = (contract.symbol for contract in self.option_chain(self.ief))
        self.selected[day] = select_contracts(symbols, date.fromisoformat(day), spot)

    def score_day(self):
        day = self.time.date().isoformat()
        if day not in MEETINGS:
            return
        entry = datetime.combine(self.time.date(), time(13, 1))
        exit_at = datetime.combine(self.time.date(), time(14, 30))
        scored = {}
        for label, contract in self.selected.get(day, {}).items():
            # Fetch completed quote bars after the window. Only the two fixed closing marks can fill.
            bars = self.history[QuoteBar](contract.symbol, entry - timedelta(minutes=1),
                                          exit_at + timedelta(seconds=1), Resolution.MINUTE, fill_forward=False)
            marks = {bar.end_time: quote_at_close(bar) for bar in bars if bar.end_time in {entry, exit_at}}
            result = simulate_trade(marks.get(entry), marks.get(exit_at))
            scored[label] = result
            if MEETINGS[day][1]:
                self.log(f"Signal {day} {label} {contract.symbol.value} {result.status} net USD {result.pnl}")
        self.observations[day] = scored

    def on_end_of_algorithm(self):
        for label in CANDIDATES:
            coverage = Counter(self.observations.get(day, {}).get(
                label, Trade("missing_contract", None, None, None)).status for day in MEETINGS)
            self.log(f"Coverage {label} {dict(coverage)}")
        for name, days in (
            ("frozen rule", [day for day in MEETINGS if MEETINGS[day][1]]),
            ("all-window 2024–2025 diagnostic", [day for day in MEETINGS if day < "2026"]),
            ("all-window 2026 diagnostic", [day for day in MEETINGS if day >= "2026"]),
        ):
            common, ranking = paired_summary(self.observations, days)
            shares = sum(Decimal(MEETINGS[day][2]) for day in common)
            self.log(f"{name}: {len(common)}/{len(days)} common windows; 100 IEF shares USD {shares:.2f}; flat USD 0")
            for label, net, stress, roi, drawdown in ranking:
                self.log(f"{label}: net USD {net:.2f}; stress USD {stress:.2f}; "
                         f"return on premium % {roi}; realized drawdown % {drawdown:.4f}")
