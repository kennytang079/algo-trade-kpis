"""Deterministic, long-only replay of quotes and explicitly modeled bar opens."""

from dataclasses import dataclass, field
from heapq import merge


@dataclass(frozen=True, slots=True)
class Instrument:
    kind: str
    multiplier: int = 1
    underlying: str | None = None
    expiry_ms: int | None = None
    strike_micro: int | None = None
    right: str | None = None

    def __post_init__(self):
        if self.kind == "option":
            if (not self.underlying or self.expiry_ms is None or not self.strike_micro
                    or self.strike_micro < 0 or self.right not in {"call", "put"}
                    or self.multiplier <= 0):
                raise ValueError("An option needs an underlying, expiry, strike, right, and multiplier")
        elif self.kind not in {"stock", "etf"} or self.multiplier != 1:
            raise ValueError("A stock or ETF must use a multiplier of one")


@dataclass(frozen=True, slots=True)
class Observation:
    available_at_ms: int
    observed_at_ms: int
    sequence: int
    kind: str
    key: str
    bid_micro: int | None = None
    ask_micro: int | None = None
    bid_size: int | None = None
    ask_size: int | None = None
    value: int | None = None

    @property
    def midpoint(self):
        if self.kind == "bar_open":
            return self.value if self.value is not None and self.value > 0 else None
        if self.bid_micro is None or self.ask_micro is None:
            return None
        if 0 <= self.bid_micro <= self.ask_micro and self.ask_micro > 0:
            return (self.bid_micro + self.ask_micro) // 2
        return None


@dataclass(frozen=True, slots=True)
class SignalRule:
    max_age_ms: int
    minimum: int | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    id: str
    at_ms: int
    instrument: str
    target: int
    quote_max_age_ms: int
    valid_until_ms: int
    signals: dict[str, SignalRule] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PendingOrder:
    decision: Decision
    quantity: int


class Replay:
    def __init__(self, instruments, starting_cash_micro, latency_ms, fee_micro_per_unit, record,
                 *, bar_open_cost_bps=None):
        if min(starting_cash_micro, latency_ms, fee_micro_per_unit) < 0:
            raise ValueError("Cash, latency, and fee must be nonnegative")
        if bar_open_cost_bps is not None and not 0 <= bar_open_cost_bps < 10_000:
            raise ValueError("Modeled bar open cost must be between 0 and 9,999 basis points")
        self.instruments = instruments
        self.cash = starting_cash_micro
        self.latency_ms = latency_ms
        self.fee = fee_micro_per_unit
        self.bar_open_cost_bps = bar_open_cost_bps
        self.record = record
        self.quotes = {}
        self.signals = {}
        self.marks = {}
        self.positions = {}
        self.pending = {}
        self.market_value = 0
        self.fills = 0
        self.observations = 0

    def run(self, observations, decisions, end_ms):
        decisions = sorted(decisions, key=lambda decision: (decision.at_ms, decision.id))
        ids = {decision.id for decision in decisions}
        if len(ids) != len(decisions):
            raise ValueError("Decision IDs must be unique")
        for decision in decisions:
            if (decision.instrument not in self.instruments or decision.target < 0
                    or decision.quote_max_age_ms < 0
                    or not decision.at_ms < decision.valid_until_ms <= end_ms
                    or any(rule.max_age_ms < 0 for rule in decision.signals.values())):
                raise ValueError(f"Invalid decision {decision.id}")

        feed = ((row.available_at_ms, 0, row) for row in observations)
        schedule = ((decision.at_ms, 1, decision) for decision in decisions)
        last_order_key = None
        for _, source, item in merge(feed, schedule, key=lambda entry: entry[:2]):
            if source:
                self.decide(item)
                continue
            order_key = (item.available_at_ms, item.observed_at_ms, item.sequence, item.kind, item.key)
            if last_order_key is not None and order_key <= last_order_key:
                raise ValueError("Observations must be sorted and deduplicated by replay key")
            if not item.observed_at_ms <= item.available_at_ms < end_ms:
                raise ValueError("Invalid observation timestamps")
            self.observe(item)
            last_order_key = order_key

        for key, order in sorted(self.pending.items()):
            self.log_order(order, end_ms, "expired", deadline_ms=order.decision.valid_until_ms)
        expired_positions = sorted(key for key in self.positions
                                   if self.instruments[key].expiry_ms is not None
                                   and self.instruments[key].expiry_ms <= end_ms)
        if expired_positions:
            raise ValueError(f"Replay requires closing options before expiry: {expired_positions}")
        return {"cash_micro": self.cash, "equity_micro": self.cash + self.market_value,
                "positions": self.positions, "fills": self.fills, "observations": self.observations}

    def observe(self, row):
        self.observations += 1
        if row.kind == "signal":
            self.keep_latest(self.signals, row)
            return
        if row.kind not in {"quote", "bar_open"} or row.key not in self.instruments:
            raise ValueError(f"Unknown observation kind or instrument for {row.key}")
        instrument = self.instruments[row.key]
        if row.kind == "bar_open" and (self.bar_open_cost_bps is None or instrument.kind == "option"):
            raise ValueError("Bar-open fills require an explicit cost model and a stock or ETF")
        if instrument.expiry_ms is not None and row.observed_at_ms >= instrument.expiry_ms:
            return
        if not self.keep_latest(self.quotes, row):
            return
        midpoint = row.midpoint
        if midpoint is not None:
            previous = self.marks.get(row.key, midpoint)
            self.market_value += (midpoint - previous) * self.positions.get(row.key, 0) * instrument.multiplier
            self.marks[row.key] = midpoint
        self.try_fill(row)

    @staticmethod
    def keep_latest(store, row):
        previous = store.get(row.key)
        if previous and (row.observed_at_ms, row.sequence) < (previous.observed_at_ms, previous.sequence):
            return False
        store[row.key] = row
        return True

    def decide(self, decision):
        key = decision.instrument
        at = decision.at_ms
        previous = self.pending.pop(key, None)
        if previous:
            deadline = previous.decision.valid_until_ms
            status = "expired" if deadline <= at else "superseded"
            self.log_order(previous, at, status, deadline_ms=deadline)
        quantity = decision.target - self.positions.get(key, 0)
        order = PendingOrder(decision, quantity)
        expiry = self.instruments[key].expiry_ms
        quote = self.quotes.get(key)
        if not quantity:
            return self.log_order(order, at, "already_at_target")
        if expiry is not None and at >= expiry:
            return self.log_order(order, at, "option_expired")
        if quote is None or quote.midpoint is None:
            return self.log_order(order, at, "missing_quote", quote=quote)
        if at - quote.observed_at_ms > decision.quote_max_age_ms:
            return self.log_order(order, at, "stale_quote", quote=quote)
        for name, rule in decision.signals.items():
            signal = self.signals.get(name)
            if signal is None or signal.value is None:
                return self.log_order(order, at, "missing_signal", signal_key=name)
            if at - signal.observed_at_ms > rule.max_age_ms:
                return self.log_order(order, at, "stale_signal", signal=signal)
            if rule.minimum is not None and signal.value < rule.minimum:
                return self.log_order(order, at, "signal_below_minimum", signal=signal)
        self.pending[key] = order
        self.log_order(order, at, "submitted", quote=quote, signals=[self.signals[name] for name in decision.signals])

    def try_fill(self, quote):
        key = quote.key
        order = self.pending.get(key)
        if order is None:
            return
        decision = order.decision
        at = quote.available_at_ms
        instrument = self.instruments[key]
        deadline = decision.valid_until_ms
        if instrument.expiry_ms is not None:
            deadline = min(deadline, instrument.expiry_ms)
        if at >= deadline:
            del self.pending[key]
            return self.log_order(order, at, "expired", deadline_ms=deadline)
        if (quote.observed_at_ms <= decision.at_ms or quote.observed_at_ms < decision.at_ms + self.latency_ms
                or at - quote.observed_at_ms > decision.quote_max_age_ms or quote.midpoint is None):
            return
        quantity = order.quantity
        cost_fields = {}
        if quote.kind == "bar_open":
            price = quote.value
            cost_fields["modeled_cost_micro"] = (abs(quantity) * price * self.bar_open_cost_bps + 5_000) // 10_000
        else:
            price, depth = ((quote.ask_micro, quote.ask_size) if quantity > 0 else
                            (quote.bid_micro, quote.bid_size))
            if depth is None or depth < abs(quantity):
                return
        fees = abs(quantity) * self.fee
        cash = self.cash - quantity * price * instrument.multiplier - fees - cost_fields.get("modeled_cost_micro", 0)
        del self.pending[key]
        if cash < 0:
            return self.log_order(order, at, "insufficient_cash", quote=quote)
        self.cash = cash
        position = self.positions.get(key, 0) + quantity
        if position:
            self.positions[key] = position
        else:
            del self.positions[key]
        self.market_value += quantity * self.marks[key] * instrument.multiplier
        self.fills += 1
        self.log_order(order, at, "filled", quote=quote, price_micro=price, fee_micro=fees,
                       position=position, cash_micro=cash, equity_micro=cash + self.market_value, **cost_fields)

    def log_order(self, order, at_ms, status, **details):
        self.record({"id": order.decision.id, "instrument": order.decision.instrument,
                     "at_ms": at_ms, "quantity": order.quantity, "status": status, **details})
