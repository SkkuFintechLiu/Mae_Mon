# Pre-registration: volatility-state exposure rule (VS-1), 2026-10-26

Status: PRE-REGISTERED BEFORE ANY RUN. No market data has been read for this hypothesis, no backtest has been run, and nothing in this file grants authorization or budget. Everything below is fixed at commit time; later edits may only add dated administrative notes at the end and may not change a number, rule or gate. Research prototype only: not a trading system, no edge is claimed or implied.

## 1. Source finding and mechanism

Source: the descriptive price-formation studies on the 2019-01-02..2021-12-31 development window (`docs/PRICE_FORMATION_SENSITIVITY_20261026.md`, committed run). Study B: on days after a high past-volatility state (population SD of the previous 20 daily close-to-close returns >= 1.0%), the mean (high - low) / previous close is larger than after a low state (baseline gap 0.00531 for sh.510300 and 0.00527 for sh.510500, n=709 each; sensitivity robust in direction). Study C (volume vs |close change|, Pearson about 0.57 / 0.56) was also robust. Both are descriptive, not predictive of direction.

Mechanism (economic story, not proven): volatility clusters. After a high-volatility state, the distribution of next-session price moves is wider, so a long position carries larger intraday and close-to-close risk, and open-price execution and the 3% to 5% gap/stop error margins matter more. A long-only holder can respond only through exposure: hold when the state is low, stay in cash when it is high. The rule uses the mechanism to scale risk. It does not forecast direction.

## 2. Competing explanations (each has a pre-declared test below)

1. Pure volatility clustering. The range effect is mechanical and does not imply that avoiding high-state sessions improves net outcomes. Test: gates A and C.
2. Leverage effect / rebound. High volatility often follows drawdowns, and rebounds start inside high-state sessions, so staying out forgoes return. Test: gate C3 (return give-up cap) and gate D.
3. One-episode dependence. Any drawdown reduction comes from a single crash (Feb to Mar 2020). Test: gate A3 (improvement in at least 2 of 3 folds).
4. Whipsaw and cost. A single threshold near typical volatility flips often, and costs eat the benefit. Test: gates B and C2.
5. Data and accounting artifacts. Price-only raw account, unmodelled cash dividends (sh.510300 has 3 cash ex-dates in the window, sh.510500 none, per the archived issuer notices), suspended or missing sessions, calendar proxies. They affect strategy and benchmarks alike and are listed as limits, not tested.

## 3. Exact strategy spec (single, no search)

- Universe and data: sh.510300 and sh.510500, local BaoStock raw (unadjusted) daily bars already authorized for local historical research. Raw-price cash account, price-only return basis. No dividends, no split adjustment (no split lies in the window).
- State, computed at the close of session t using only closes up to t: v_t = population standard deviation (`statistics.pstdev`) of the 20 close-to-close simple returns ending at t (21 closes, t-20..t). State is HIGH if v_t >= 0.01, else LOW. The boundary 0.01 is the study-B boundary and is not tuned. v_t is undefined (no action, stay flat) until 21 closes exist.
- Decision at close t: if LOW and flat, set an entry signal; if HIGH and long, set an exit signal; otherwise no change. No hysteresis, no filters, no parameters beyond the two above.
- Execution: the existing delayed-open convention. The signal set at close t executes at the open of the next supplied session (t+1), with the engine's open-fill proxy and its delay-on-unfillable behavior. Long-only, one position per symbol, unleveraged, no shorting, T+1 selling as in the engine.
- Account and costs (existing engine, existing `config/backtest_baseline.json` values): initial cash 100,000 CNY, reserve ratio 0.05, lot 100, commission 0.03% per side with 5 CNY minimum, slippage 5 bp per side. `max_holding_days` = 400 so the holding cap never binds. The only exit is the HIGH-state signal (engine `exit_signals`), plus the engine's end-of-fold forced close at the last close (a marked statistical exception, applied equally to all arms).
- Fixed cost/delay scenarios, identical to the frozen family contract: primary (slippage 5 bp, extra entry delay 0), cost_stress (10 bp, 0), entry_delay_stress (5 bp, +1 session on entries only).
- Grid: none. Parameters are the single set above.

## 4. Evaluation design

- Folds: three independent annual folds, 2019, 2020, 2021 (each starts with 100,000 CNY flat, entries allowed only inside the fold, last-day forced close). Cells: 2 symbols x 3 folds x 3 scenarios = 18 candidate cells, one engine call each, run once, no retry, no re-tuning.
- Data windows: the evaluation values are 2019-01-01..2021-12-31 only. 2018 sessions are used only to warm the 20-return state (as in the frozen protocols) and never to trade. No values before 2018 are read. 2022 is excluded. 2023 is diagnostic-only and is not read here. 2024-2025 are blinded and must not be read or used.
- Controls, same engine and folds, primary scenario only: (a) buy-and-hold per symbol per fold (enter at the first session open of the fold with the engine's full-reserve sizing, hold to the forced close); (b) the frozen 20/10/20 channel strategy with the baseline config (20-close breakout entry, 10-low exit, 20-session cap) per symbol per fold. Controls are fixed comparators, not hypotheses. Total engine calls: 18 + 6 + 6 = 30.
- Multiplicity: this adds one hypothesis to the prior development record (558 cells counted in the README). No p-value, independence, winner or corrected-significance claim will be made. Status can never exceed DEVELOPMENT_SUPPORT.

## 5. Acceptance gates and falsification conditions (all numbers fixed now)

Metrics per cell: net price return `price_return`, `max_drawdown` (equity-based, fraction), `round_trips`, `total_cost`, `gross_turnover`, from the engine result. Per scenario: mean fold return over the 6 symbol-fold cells; worst-fold drawdown = max over the 6 cells.

Deterministic prechecks (A7/A8 style, run before any gate is read): (P1) equity identity and `return_basis=price_only` through the existing accounting validators; (P2) every cell executed with the signals built only from closes up to t (checked by a prefix-causality test: truncating future bars does not change any earlier signal); (P3) trade ledger present and closed-trade net profit reconciles with fold return within the existing tolerance; (P4) window check: no bar after 2021-12-31 or before 2018-01-01 was loaded. Any failure stops the run as INVALID, not as a market result.

- Gate A (risk; failure => REJECTED):
  - A1 worst-fold drawdown <= 0.10 in each of the 3 scenarios;
  - A2 per symbol, primary: candidate worst-fold drawdown <= 0.75 x buy-and-hold worst-fold drawdown;
  - A3 per symbol, primary: candidate fold drawdown <= buy-and-hold fold drawdown in at least 2 of the 3 folds.
- Gate B (sample; failure => INCONCLUSIVE, no efficacy conclusion): in every scenario, each of the 6 cells has >= 1 round trip and each symbol has >= 3 round trips over its 3 folds. Reported flag, not a gate: more than 24 round trips in any cell is labelled cost-whipsaw.
- Gate C (return and cost; failure => REJECTED):
  - C1 mean net fold return > 0 in each of the 3 scenarios;
  - C2 primary: total cost <= 2.0% of initial cash (2,000 CNY) in every cell;
  - C3 per symbol, primary: candidate mean fold return >= buy-and-hold mean fold return - 0.15.
- Gate D (benchmark; failure => NOT_BETTER_THAN_BENCHMARK, an equally valid negative outcome): per symbol, primary, R = mean fold return / worst-fold drawdown; candidate R must exceed both the buy-and-hold R and the 20/10/20 R. If a denominator is 0 the comparison is undefined and counts as a failure.
- Gate E (mechanism stability, descriptive precheck of the source finding on the same data): per symbol-fold, mean next-session (high - low) / previous close after HIGH minus after LOW. Cells with fewer than 10 HIGH or fewer than 10 LOW sessions are undefined. If fewer than 4 of 6 cells are defined, or the difference is <= 0 in 2 or more defined cells, the outcome is capped at INCONCLUSIVE and the mechanism is reported as unstable on this window.
- Precedence: INVALID (prechecks) > REJECTED (A) > INCONCLUSIVE (B or E) > REJECTED (C) > NOT_BETTER_THAN_BENCHMARK (D) > DEVELOPMENT_SUPPORT. All failed gates are listed, not just the first.
- Pre-declared negative outcome: REJECTED, INCONCLUSIVE and NOT_BETTER_THAN_BENCHMARK are first-class results. They are reported in full, the rule is not modified, retried or re-parameterized, and nothing is promoted.
- Reported diagnostics, not gates: time in market, number of state flips, round trips by cell, total cost, turnover, per-fold returns for all arms, fraction of sessions in HIGH state.

## 6. What a strategy built on this may and may not claim

May claim (only if it reaches DEVELOPMENT_SUPPORT): on the 2019-2021 development window, under the stated price-only raw account and cost model, the exposure rule met the pre-declared risk and cost gates against the stated controls.

May not claim: any trading edge, return forecast, alpha, out-of-sample or independent validation, robustness beyond the three annual folds, suitability for live or paper trading, tradeability (open-fill proxy, no depth or status data), total return (no dividends), or causal mechanism. It does not replace the 20/10/20 benchmark. Results on 2022, 2023 or 2024-2025 are not implied, and those windows stay unused.

## 7. Execution prerequisites (not granted by this document)

Running the 30 engine calls requires the project's existing governance path (a registered candidate, a protocol-bound task and a ledger grant with the exact cell budget). Whether that path exists is assessed after this commit and recorded as a dated note below. If it does not, the hypothesis stays pre-registered and unrun.

## Administrative note, 2026-10-26 (added after registration; changes no number, rule or gate)

Authorization check result: NOT RUN. Read-only inspection of the code, `config/optimization_policy.json` and the persistent queue shows no legitimate path to run VS-1 without a new owner-granted, protocol-bound budget:

- `config/optimization_policy.json` binds two hypotheses (36/36 cells used, no reset). Its `confirmed_by_user` fields may only be set by the user, and the agent must not edit them.
- The only precedent for a new market-backtest batch is `user-family18:<protocol sha>`: a ledger grant bound to an exact frozen protocol hash, one registered task and `max_backtests=18`, executed by `family_backtest.py`, which is hard-coded to that mean-reversion protocol. There is no generic entry point (`research_recovery` offers no `--protocol`). The `backtest` CLI would sidestep the registry, cell accounting and the multiplicity record, so it was not used.
- Registering VS-1 would need new records in the persistent Strategy Registry, a new protocol-bound task, and a new ledger grant that records an owner decision; none exists. The queue already holds `volatility_state_development_experiment` (BLOCKED_PERMISSION): a different, earlier-frozen exposure-sizing experiment (18 pairs / 36 engine calls) that is also awaiting a grant. It is not VS-1 and was not touched.

Smallest owner decisions that would unblock: either (a) grant a new protocol-bound budget of 18 candidate cells plus 12 control calls for VS-1 (record the grant, register the strategy and a task, and add a run module that binds this file's hash), or (b) decide not to run VS-1 and instead authorize the already-frozen volatility experiment. Until then VS-1 stays pre-registered and unrun; no data was read and no state was changed.
