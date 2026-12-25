from .replay import Decision, Instrument, Observation, SignalRule


def fixture():
    dollar = 1_000_000
    instruments = {key: Instrument("etf") for key in ("IEF", "STALE", "MISSING")}

    def quote(at, key, bid, ask):
        return Observation(at, at, 0, "quote", key, bid * dollar, ask * dollar, 100, 100)

    observations = [
        quote(0, "STALE", 99, 100),
        Observation(5, 5, 0, "signal", "macro", value=2),
        quote(10, "IEF", 99, 100),
        Observation(12, 12, 0, "signal", "cut_odds", value=650_000),
        Observation(25, 15, 0, "signal", "macro", value=0),
        quote(25, "IEF", 100, 101),
        quote(30, "IEF", 100, 101),
        quote(60, "IEF", 104, 105),
        quote(70, "IEF", 105, 106),
    ]
    decisions = [
        Decision("entry", 20, "IEF", 2, 50, 60,
                 {"macro": SignalRule(100, 1), "cut_odds": SignalRule(50, 600_000)}),
        Decision("missing", 20, "MISSING", 1, 50, 60),
        Decision("stale", 20, "STALE", 1, 5, 60),
        Decision("after-revision", 50, "IEF", 3, 50, 60, {"macro": SignalRule(100, 1)}),
        Decision("exit", 60, "IEF", 0, 50, 90),
    ]
    return instruments, observations, decisions
