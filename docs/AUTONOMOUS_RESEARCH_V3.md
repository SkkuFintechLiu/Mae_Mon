# MarketLab Autonomous Research V3

## What it does

V3 is a persistent, evidence-triggered research loop layered over V2. It reads V2 Research Memory without writing to the V2 database, derives typed opportunities from prior Critic/data-quality findings and stored theory, ranks them using research value, evidence increment, cost, feasibility, available sample, permission and resource checks, then freezes an immutable experiment plan before any registered handler runs. The queue, decisions and memory live under a separate V3 state directory.

The supported executor registry is fixed: `descriptive_condition`, `time_series_prediction_control`, `strategy_cost_sensitivity`, `market_state_condition`, and `robustness_falsification`. V3 does not evaluate or execute generated code. Every plan pins its method, hypothesis/falsifier, authorized symbols and dates, consent/authorization fingerprints, raw and projected data fingerprints, code fingerprint, sample availability and resource limits. Data rows are projected to the authorized windows before metrics are computed.

A separate read-only Critic review checks provenance and permission, sample adequacy/power, independence claims, multiplicity/resources, interval overlap, hypothesis alignment, evidence increment and research path dependence. Insufficient results stay diagnostic and do not become trading signals. Repeated ticks rescan current memory and preserve blocked opportunities; completed source/type pairs are not rerun, while a previously blocked opportunity that becomes eligible receives a new identity pinned to its permission and data fingerprints. Pause, resume and stop are persisted in the V3 state directory.

## Current scope and blocked work

The inherited grant remains limited to `sh.510300` and `sh.510500`, with training dates 2018–2021 and retrospective 2023. 2022 remains excluded; 2024–2025 are barred and are not proposed as substitute validation data. BaoStock upstream data-use rights are still unverified. V3 cannot independently replicate the result without an authorized untouched window, and cannot resolve the 510500 adjustment issue without an independently verified issuer/share ledger. Those candidates remain blocked rather than weakened or redirected.

The current V2 finding generates three concrete directions: a registered descriptive overlap audit, an independent-window replication request, and a corporate-action reconciliation request. Only the overlap audit was executable under existing data and permissions. The other two were retained as blocked opportunities. All five executor types are implemented and covered by fixture tests; the actual run did not execute all five.

## Archived validation run

V3's first actual run is in `runs/autonomous_research_v3_validation_20261025/`, research ID `fb6652afad56113d05d893e8` (queue task `c6ba5f93439e483883b244cf1e80ef23`). Its frozen plan hash is `0294b96fed610c23135a2ddb2cded769d43bed41a7da1c5dacf515b64958b0c3`; raw-result hash is `48ba10af526f834768a126aa923ff06219c0144886a6e900258a8e5d1e833314`; original Critic artifact hash is `dc5539ba88f633f0a7202b9dd16318ef3a994dd4536a3f9e9beb8f7a010e8b68`.

The overlap audit found 9 event windows and 3 greedy non-overlapping windows for 510300, and 13 event windows and 5 greedy non-overlapping windows for 510500; each had 12 overlapping pairs. It computed no forward-return metrics. The regime diagnosis remains `evidence_insufficient_for_regime_effect`, not an investment conclusion. Historical Critic reviews are preserved as immutable artifacts (`critic.json`, `critic_v3_addendum.json`, and `critic_v3_final_review.json`). The latest method-specific review is `critic_v3_claim_review.json` (SHA-256 `4a8601244517119d0ee76db3600a49477e69be48210057ef4b6b42b60df7c94d`): it permits only the descriptive overlap-count statement, explicitly marks `independent_evidence` false, and retains caution on sample, overlap, data quality and research-path dependence.

A restart was exercised after the completed run. It returned `waiting_no_eligible_task`, with the original completed task at one attempt; the accidental duplicate ready record from the earlier buggy restart was append-only blocked. V2 memory's SHA-256 remained `bc1de77821e0c44b488dd7c321aa61bd866b4545728c6af5b114a3593f7bf0e2`.

## Running the loop

Use a dedicated V3 state directory; do not point `--state` at V2:

```sh
python3 -m marketlab.autonomous_research_v3 run \
  --state runs/autonomous_research_v3 \
  --v2-state runs/autonomous_research_v2_validation_20261024

python3 -m marketlab.autonomous_research_v3 serve \
  --state runs/autonomous_research_v3 \
  --v2-state runs/autonomous_research_v2_validation_20261024
```

The CLI also supports `status`, `pause`, `resume`, and `stop`. `serve` defaults to a 300-second tick interval and can be bounded with `--max-ticks`. `--data-root` selects the local source directory, but does not grant rights or expand the fixed V2 data/window scope.

## Limits

V3 is a local, deterministic orchestration loop, not an autonomous literature crawler or a general-purpose hypothesis generator. New literature/data/evidence must first be added to the local memory or an authorized source; the next tick re-ranks what is present. The current opportunity engine has evidence-specific triggers for the findings above, rather than arbitrary exploration. No broader grant, data-use rights, independent window, issuer ledger, or live deployment has been verified.
