# IEF FOMC strategy adaptation

**Current decision: keep the frozen paper rule.** The 2024–2026 backtest matched 15 of 24 meetings. The rule traded twice, won once, and earned $0.19 at 2 basis points per side. It lost $11.51 at 5 basis points per side. Flat earned $0 and always-long lost $103.38 at the primary cost. The forward KPI tracker has zero matched meetings at the initial review. This evidence supports improving coverage and testing candidates in shadow. The historical study is in `research/fomc-2024-2026-backtest.md` in the workspace. [Forward KPI tracker](PAPER_KPIS.md)

The frozen rule buys 100 IEF shares at 1:01 p.m. Eastern when the midpoint for a Kalshi contract on an exact 25-basis-point cut has risen by strictly more than 1 percentage point between the prior trading session's and the meeting day's 1:00 p.m. cutoffs. It exits at 2:30 p.m. Compare every candidate with the frozen rule, always-long, and flat on the same usable meeting windows. Score a valid cash decision at $0 and report missing windows separately.

## Run a candidate review

From the Algo Trade workspace, compare the frozen rule with a 1.5-percentage-point threshold.

```sh
python3 -m algo_trade.strategy_review --threshold-pp 1.5
```

The command reads the historical replay ledger and forward meeting snapshots. It prints after-cost P&L, win rate, profit factor, expectancy per trade, and realized max drawdown for each cost assumption. Historical scoring uses the recorded minute-open fill model. Forward scoring uses captured IEX midpoints. The results are separate because each source represents a different fill model. Actual Alpaca fills and daily account equity remain available in the KPI tracker. The command can run without broker credentials and reads local files only.

At 2 basis points per side the illustrative 1.5-point threshold earns $13.05 on one historical trade. It skips the December 2025 loss because the observed change was exactly 1.5 points. That single skipped loss explains the full $12.86 improvement. Record this result as an experiment on previously reviewed data.

## Use the KPIs to choose what to change

| Signal in the KPI tracker | Action |
| --- | --- |
| Low matched-window coverage or missing odds pairs | Fix collection first. Track missing contracts, stale candles, and missing entry and exit quotes separately. |
| Negative net P&L or deteriorating expectancy on matched windows | Identify the pattern using dated meeting rows. Define one candidate change, such as a stricter threshold, then freeze it before the next forward meeting. |
| Shadow edge disappears under higher costs or there are missed fills | Compare simulated broker fills with the corresponding IEX snapshots by leg. Investigate timing, spread, and execution before retuning the signal. |
| Daily equity falls or drawdown worsens | Reconcile broker fills, external account activity, and positions. Use the agreed drawdown limit to trigger a review of the candidate's paper eligibility. |
| Win rate improves while P&L or average loss worsens | Review expectancy and the win and loss sizes. Optimize net P&L per eligible meeting, including valid meetings spent in cash. |

At each review, record the candidate version, eligible dates, rule and feature definitions, cost assumptions, chosen drawdown limit, and the result. Compare paired P&L differences per meeting in chronological order. Report both eligible and traded counts alongside wins, loss sizes, expectancy, and max drawdown. Treat daily account equity as an account-level risk check because unrelated activity can move it. Use each completed meeting as one observation even when it has many bars, strikes, or quote updates.

Keep candidates in shadow until an untouched forward sample shows positive paired improvement over the frozen rule and positive P&L against flat at both 2 and 5 basis points per side. Record performance against always-long, require drawdown within the agreed limit, and check how much the result depends on any one meeting. Report 10 basis points as a stress scenario. Before testing, record the review date or eligible-meeting target and the smallest improvement worth pursuing. With enough independent meeting groups, use a paired meeting-level interval for the improvement and keep gathering evidence if the interval includes zero. Meeting results can cluster by policy regime, so test survival across chronological periods before making a promotion decision.

Use the regular review to record whether to continue collecting, reject a candidate, or promote a specific version to paper. Promote through a deliberate config change with the previous frozen version available for rollback. Daily account marks and periodic KPI reports provide monitoring. Strategy promotion is a separate decision. Research and forward execution use paper trading only.

## Add ML after collecting enough paired outcomes

1. Build a point-in-time dataset with one row per IEF FOMC meeting. Start with the Kalshi midpoint, prior-session change, spread and age when available, and a pre-cutoff IEF return. Store the time each input became usable. Verify comparable contract terms and feed coverage before adding Polymarket. Keep missing inputs and their reasons visible.
2. Train a regularized linear model to estimate the gross 100-share IEF P&L for the fixed entry and exit. Use matched always-long proxy outcomes on eligible meetings, including meetings the frozen rule spent in cash. A candidate goes long only if the estimated P&L exceeds the estimated round-trip cost plus a buffer chosen on earlier data. Keep the existing hours and sizing during this first comparison.
3. Fit preprocessing and tune parameters using earlier meetings and evaluate on later groups in a walk-forward replay. Keep all rows associated with one policy announcement on the same side of each split. The 2024–2026 results have already been examined and can support development. Reserve newly observed meetings for a locked shadow evaluation. Widening the asset universe increases throughput needs while outcomes on the same announcement can still move together. [Scikit-learn on time-series validation](https://scikit-learn.org/stable/modules/cross_validation.html#cross-validation-of-time-series-data)
4. If testing an ML forecast of the Fed outcome, score its event probabilities with Brier score and calibration against the prediction-market midpoint and the historical frequency baseline. Evaluate any IEF trading decision separately using after-cost P&L. A forecast can predict an exact cut accurately and still add little information about IEF's intraday return.
5. Save each candidate's version, ordered feature schema, data cutoff, preprocessing constants, coefficients, decision buffer, and test results. Score the frozen model in shadow and log each score before its outcome is available. Refresh the model only through the same documented review, with the previous model retained for rollback.

## Where C++ fits

Keep Python for feature research and fitting while using the existing DuckDB and Parquet replay to build datasets. At the first stage, the linear model can run in either language using a small versioned coefficient and preprocessing file. If profiling shows that scoring or event replay limits throughput across the stock and option universe, move that part to C++. Check feature values, scores around the trade threshold, decisions, fills, and P&L against the same Python fixtures before swapping runtimes. Models needing a portable execution graph can use ONNX Runtime's C++ API once they have passed the same parity checks. [ONNX Runtime C++ API](https://onnxruntime.ai/docs/api/c/c_cpp_api.html)
