# FOMC IEF paper-trading KPIs

Forward results only. The historical 2024–2026 study recorded two odds-strategy trades, a 50% win rate, and $0.19 net at the primary modeled cost.

## Daily paper portfolio equity

Started on 2026-12-24 with $100,000.00 in verified Alpaca paper equity.

| Trading date | Closing equity | Daily change | Daily return | Since start |
| --- | ---: | ---: | ---: | ---: |
| 2026-12-24 | — | — | — | — |

Daily change is measured from the previous recorded trading session's close. The first session uses starting equity. Missing marks leave daily change blank, and weekends and exchange holidays have no rows. This account-level equity change includes the effects of any external activity.

## Non-FOMC rehearsal

2026-12-28 · armed. Read-only IEF quote capture with a simulated always-long baseline. FOMC rules stay in cash because there is no decision on this date.

| IEF shares | Cost per side | Always-long net P&L | Flat P&L |
| ---: | ---: | ---: | ---: |
| 100 | 2 bps | — | — |

Rehearsal results are excluded from the FOMC performance totals and account equity.

## Forward performance

The 2027-01-27 test compares a strict 1.5-percentage-point shadow threshold with the original 1-point rule. Alpaca paper orders use the original rule.

| Portfolio | Closed trades | Wins | Losses | Break-even | Win % | P&L | Avg. P&L | Avg. win | Avg. loss | Profit factor | Max drawdown |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Odds strategy · shadow | 0 | 0 | 0 | 0 | — | $0.00 | — | — | — | — | — |
| 1.5-point candidate · shadow | 0 | 0 | 0 | 0 | — | $0.00 | — | — | — | — | — |
| Always-long · shadow | 0 | 0 | 0 | 0 | — | $0.00 | — | — | — | — | — |
| Flat · shadow | 0 | 0 | 0 | 0 | — | $0.00 | — | — | — | — | — |
| Odds strategy · Alpaca paper fills | 0 | 0 | 0 | 0 | — | $0.00 | — | — | — | — | — |

- Watched meetings: 0. Valid odds pairs: 0. Matched shadow windows: 0.
- Broker entry intents: 0. Entries with a fill: 0. Entry fill rate: —. Closed broker round trips: 0.
- Matched shadow odds strategy minus always-long P&L: —.
- Candidate matched windows: 0. Awaiting a matched candidate window.
- Private pre-entry ML feature records: 0.
- Recorded session statuses are empty.

Win rate is wins divided by completed round trips, including break-even trades in the denominator. Profit factor is gross winning P&L divided by absolute gross losing P&L. Drawdown uses realized end-of-window equity from $100,000 and excludes intraday mark-to-market dips. Shadow P&L uses captured IEX midpoints less 2 bps per side. Alpaca P&L uses its simulated fills before additional modeled costs.

Positive shadow P&L against flat and a positive matched P&L difference against always-long are the forward performance comparisons. Review the trade count, costs, drawdown, and missing-window rate alongside win rate.

## Meeting log

| Meeting | Capture status | Original rule | Candidate | Original shadow P&L | Candidate shadow P&L | Always-long shadow P&L | Flat P&L | Alpaca paper P&L |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |

Generated from local paper-run records. Credentials, account and order identifiers, and pre-entry data stay local.
