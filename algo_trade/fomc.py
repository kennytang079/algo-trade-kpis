"""Historical FOMC event study with explicitly modeled IEF minute-open fills."""

import csv
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from statistics import mean
from zoneinfo import ZoneInfo

from .replay import Decision, Instrument, Observation, Replay, SignalRule


EASTERN = ZoneInfo("America/New_York")
MICRO = 1_000_000
STRATEGIES = ("odds_change", "flat", "always_long")


@dataclass(frozen=True)
class Protocol:
    dataset_id: str
    instrument: str
    forecast_lead_minutes: int
    odds_max_age_minutes: int
    entry_delay_minutes: int
    exit_after_minutes: int
    shares: int
    starting_cash_micro: int
    odds_change_min_micro: int
    primary_cost_bps: int
    sensitivity_cost_bps: list[int]

    def __post_init__(self):
        if (not 0 < self.entry_delay_minutes < self.forecast_lead_minutes == 60
                or min(self.odds_max_age_minutes, self.exit_after_minutes, self.shares, self.starting_cash_micro) <= 0
                or not 0 <= self.odds_change_min_micro < MICRO
                or self.primary_cost_bps not in self.sensitivity_cost_bps
                or len(self.sensitivity_cost_bps) != len(set(self.sensitivity_cost_bps))
                or any(not 0 <= bps < 10_000 for bps in self.sensitivity_cost_bps)):
            raise ValueError("Invalid FOMC study protocol for the one-hour inventory")

    def times(self, release):
        cutoff = release - timedelta(minutes=self.forecast_lead_minutes)
        delay = timedelta(minutes=self.entry_delay_minutes)
        exit_fill = release + timedelta(minutes=self.exit_after_minutes)
        return cutoff, cutoff + delay, exit_fill - delay, exit_fill


@dataclass(frozen=True)
class Candle:
    end: datetime
    midpoint_micro: int


def micros(value):
    return int((Decimal(value) * MICRO).to_integral_value(rounding=ROUND_HALF_UP))


def timestamp_ms(value):
    return int(value.timestamp() * 1_000)


def candle(row, prefix, cutoff, max_age_minutes):
    if not row[f"{prefix}_end_utc"]:
        return None
    end = datetime.fromisoformat(row[f"{prefix}_end_utc"])
    if not timedelta(minutes=1) <= cutoff - end <= timedelta(minutes=max_age_minutes):
        return None
    bid, ask = (Decimal(row[f"{prefix}_{side}"]) for side in ("bid", "ask"))
    if not 0 <= bid <= ask <= 1 or ask == 0:
        raise ValueError(f"Invalid Kalshi candle for {row['meeting']} at {end}")
    return Candle(end, micros((bid + ask) / 2))


def read_opens(path, required_times):
    opens = {}
    required_dates = {at.astimezone(EASTERN).date().isoformat() for at in required_times}
    with path.open(newline="", encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            if row["datetime_et"][:10] not in required_dates:
                continue
            at = datetime.fromisoformat(row["datetime_et"])
            at = at.replace(tzinfo=EASTERN) if at.tzinfo is None else at.astimezone(EASTERN)
            if at not in required_times:
                continue
            price = micros(row["open"])
            if price <= 0 or at in opens:
                raise ValueError(f"Invalid or duplicated IEF open at {at}")
            opens[at] = price
    return opens


def forecast_score(pairs):
    if not pairs:
        return {"meetings": 0, "brier": None, "log_loss": None}
    return {"meetings": len(pairs), "brier": mean((p - y) ** 2 for p, y in pairs),
            "log_loss": mean(-math.log(max(1e-12, p if y else 1 - p)) for p, y in pairs)}


def prepare(inventory, bars, protocol):
    with inventory.open(newline="") as stream:
        rows = sorted(csv.DictReader(stream), key=lambda row: row["fed_statement_utc"])
    releases = {row["meeting"]: datetime.fromisoformat(row["fed_statement_utc"]) for row in rows}
    if not rows or len(releases) != len(rows):
        raise ValueError("Expected distinct scheduled meetings in the inventory")
    outcomes = {}
    for row in rows:
        outcome = row["kalshi_result"]
        label = int(int(row["target_change_bp"]) == -25)
        if row.get("contract_status") == "not_found":
            if outcome or row["60m_end_utc"] or row["prior_60m_end_utc"]:
                raise ValueError(f"Missing contract has market observations for {row['meeting']}")
            outcomes[row["meeting"]] = releases[row["meeting"]], label
            continue
        if outcome not in {"yes", "no"} or (outcome == "yes") != label:
            raise ValueError(f"Contract and official result disagree for {row['meeting']}")
        outcomes[row["meeting"]] = (datetime.fromisoformat(row["kalshi_settlement_utc"]), label)
    opens = read_opens(bars, {at for release in releases.values() for at in protocol.times(release)})
    observations, events, market_pairs, frequency_pairs = [], [], [], []
    for row in rows:
        meeting = row["meeting"]
        release = releases[meeting]
        cutoff, entry, exit_order, exit_fill = protocol.times(release)
        prior_cutoff = datetime.combine(cutoff.astimezone(EASTERN).date() - timedelta(days=1),
                                        cutoff.astimezone(EASTERN).timetz())
        current = candle(row, "60m", cutoff, protocol.odds_max_age_minutes)
        prior = candle(row, "prior_60m", prior_cutoff, protocol.odds_max_age_minutes)
        known_labels = [label for key, (resolved, label) in outcomes.items()
                        if releases[key] < cutoff and resolved < cutoff]
        frequency = (sum(known_labels) + 1) / (len(known_labels) + 2)
        label = outcomes[meeting][1]
        if current:
            market_pairs.append((current.midpoint_micro / MICRO, label))
            frequency_pairs.append((frequency, label))
        missing_bars = [at.isoformat() for at in (cutoff, entry, exit_order, exit_fill) if at not in opens]
        reasons = []
        if row.get("contract_status") == "not_found":
            reasons.append("missing_contract")
        elif current is None or prior is None:
            reasons.append("missing_odds")
        if missing_bars:
            reasons.append("missing_ief_bar")
        delta = current.midpoint_micro - prior.midpoint_micro if current and prior else None
        events.append({"meeting": meeting, "kalshi_ticker": row["kalshi_ticker"],
                       "release_utc": release.isoformat(), "cutoff_utc": cutoff.isoformat(),
                       "entry_utc": entry.isoformat(), "exit_order_utc": exit_order.isoformat(),
                       "exit_utc": exit_fill.isoformat(), "event_outcome": label,
                       "market_probability": current.midpoint_micro / MICRO if current else None,
                       "market_candle_end_utc": current.end.isoformat() if current else None,
                       "prior_probability": prior.midpoint_micro / MICRO if prior else None,
                       "prior_candle_end_utc": prior.end.isoformat() if prior else None,
                       "odds_change_micro": delta, "odds_change_pp": delta / 10_000 if delta is not None else None,
                       "frequency_probability": frequency, "past_labels": len(known_labels),
                       "entry_open_micro": opens.get(entry), "exit_open_micro": opens.get(exit_fill),
                       "eligible": not reasons, "skip_reason": "|".join(reasons),
                       "missing_ief_bar_times": "|".join(missing_bars)})
        if reasons:
            continue
        observations.append(Observation(timestamp_ms(current.end + timedelta(minutes=1)),
                                        timestamp_ms(current.end), 0, "signal", "odds_change", value=delta))
        for at in sorted({cutoff, entry, exit_order, exit_fill}):
            observations.append(Observation(timestamp_ms(at), timestamp_ms(at), 0, "bar_open",
                                            protocol.instrument, value=opens[at]))
    observations.sort(key=lambda row: (row.available_at_ms, row.observed_at_ms, row.sequence, row.kind, row.key))
    return events, observations, {"market": forecast_score(market_pairs), "frequency": forecast_score(frequency_pairs)}


def assess(strategy, cost_bps, events, observations, protocol):
    decisions = []
    for event in events:
        if not event["eligible"]:
            continue
        cutoff, entry, exit_order, exit_fill = [timestamp_ms(datetime.fromisoformat(event[field]))
                                                for field in ("cutoff_utc", "entry_utc", "exit_order_utc", "exit_utc")]
        prefix = event["meeting"]
        rules = {"odds_change": SignalRule(protocol.odds_max_age_minutes * 60_000,
                                           protocol.odds_change_min_micro + 1)} if strategy == "odds_change" else {}
        decisions.extend([Decision(f"{prefix}-entry", cutoff, protocol.instrument,
                                   0 if strategy == "flat" else protocol.shares, 60_000, entry + 1, rules),
                          Decision(f"{prefix}-exit", exit_order, protocol.instrument, 0, 60_000, exit_fill + 1)])
    ledger = []
    if not decisions:
        raise ValueError("The backtest requires at least one meeting with matched odds and IEF bars")
    replay = Replay({protocol.instrument: Instrument("etf")}, protocol.starting_cash_micro,
                    protocol.entry_delay_minutes * 60_000, 0, ledger.append, bar_open_cost_bps=cost_bps)
    result = replay.run(observations, decisions, decisions[-1].valid_until_ms)
    fills = [row for row in ledger if row["status"] == "filled"]
    expected = sum(event["eligible"] and (strategy == "always_long" or
                   (strategy == "odds_change" and event["odds_change_micro"] > protocol.odds_change_min_micro))
                   for event in events)
    if result["positions"] or len(fills) != 2 * expected:
        raise ValueError(f"{strategy} replay did not fill both legs of each expected round trip")
    turnover = sum(abs(row["quantity"]) * row["price_micro"] for row in fills)
    costs = sum(row["modeled_cost_micro"] for row in fills)
    net = result["cash_micro"] - protocol.starting_cash_micro
    return {"strategy": strategy, "cost_bps_per_side": cost_bps, "round_trips": len(fills) // 2,
            "gross_pnl_micro": net + costs, "modeled_cost_micro": costs, "net_pnl_micro": net,
            "net_return_pct": 100 * net / protocol.starting_cash_micro, "turnover_micro": turnover}, ledger


def run(inventory, bars, config, output, manifest):
    protocol = Protocol(**json.loads(config.read_text()))
    events, observations, scores = prepare(inventory, bars, protocol)
    summaries = []
    output.mkdir(parents=True)
    with (output / "ledger.jsonl").open("x") as stream:
        for bps in protocol.sensitivity_cost_bps:
            for strategy in STRATEGIES:
                summary, ledger = assess(strategy, bps, events, observations, protocol)
                summaries.append(summary)
                for row in ledger:
                    stream.write(json.dumps({"strategy": strategy, "cost_bps_per_side": bps, **row},
                                            default=asdict, sort_keys=True) + "\n")
    for filename, rows in [("meetings.csv", events), ("strategy-summary.csv", summaries)]:
        with (output / filename).open("x", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    report = {"protocol": asdict(protocol), "input_manifest": manifest,
              "meetings": len(events), "trade_eligible_meetings": sum(event["eligible"] for event in events),
              "forecast_scores": scores, "strategies": summaries}
    (output / "summary.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(f"Replayed {report['trade_eligible_meetings']} of {report['meetings']} FOMC windows")
    for row in summaries:
        if row["cost_bps_per_side"] == protocol.primary_cost_bps:
            print(f"{row['strategy']}: {row['round_trips']} round trips, net USD {row['net_pnl_micro'] / MICRO:+.2f}")
    print(f"Report: {output / 'summary.json'}")
