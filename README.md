# algo-trade-kpis
Paper-only FOMC and IEF forward-test KPI tracker

## Project code

- [Python package](algo_trade/) for historical replay, Monte Carlo drawdown, FOMC signals, ML research, and Alpaca Paper watching.
- [QuantConnect IEF options study](research/ief-options-quantconnect.py) for historical simulation.
- [Tests](tests/) and [paper-account setup launcher](Configure%20Alpaca%20Paper.command).
- [Forward KPIs](PAPER_KPIS.md) and [strategy adaptation guide](STRATEGY_ADAPTATION.md).

Run the self-contained simulator fixture and tests from the repository root.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m algo_trade fixture --output runs/fixture
.venv/bin/python -m unittest discover -s tests
```

The two historical regression tests need the local 2025 and 2024–2026 FOMC coverage and IEF minute-open CSV files under `research/`. A clean checkout skips those tests until the inputs are available. Replays write into the ignored `runs/` directory. Paper credentials, Gmail subscription state, and local portfolio records are also stored there.

To configure the email preference helper in a checkout, copy [the example configuration](research/saturday-report-delivery.example.json) to `research/saturday-report-delivery.json` and set the local recipient and start date. That local configuration is ignored by Git.

## Schedule the IEF rehearsal

Use [Schedule IEF Rehearsal.command](Schedule%20IEF%20Rehearsal.command) on the Mac running the paper service. Enter a trading date in `YYYY-MM-DD` form, or press Return to choose today before 9:50 a.m. Pacific. You can also use `python3 -m algo_trade.paper_rehearsal --date YYYY-MM-DD` from the repository root.

The service starts at 9:50 a.m. Pacific on the selected day and captures its exit around 11:30 a.m. It needs a regular market session and an awake, online Mac with the user signed in. Rehearsals use IEF quotes to simulate always-long and flat. Moving a rehearsal retains its previous record, and the original FOMC schedule continues independently.
