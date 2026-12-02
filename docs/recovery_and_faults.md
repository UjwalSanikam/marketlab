# Recovery, branches and fault experiments

## Checkpoint contract

`Core.checkpoint` saves the normalized inputs, explicit options, source checksum, C++ executable checksum, boundary, diagnostic state and hashes of the boundary's events/fills/state/report. The JSON document has its own content checksum and is written with atomic replacement after flush/fsync.

Recovery requires the identical executable. It rebuilds the runtime from the saved input and settings, stops at the saved boundary and verifies all four prefix hashes before completing the run. This reconstructs open orders, reservations, queue-ahead estimates, scheduled events and strategy behavior through deterministic replay. The state export includes book levels, open-order queues, reservations, scheduler metadata, order/command counters, risk halt and strategy balances.

This is a replay-based historical checkpoint. It does not deserialize C++ callbacks, provide constant-time recovery, or checkpoint arbitrary external Python state. The reference historical strategy is deterministic; arbitrary user callbacks, external services and synthetic-agent process state are outside this checkpoint format. The native callback interface and its engine instances remain single-use.

Examples:

```text
python -m marketlab checkpoint --boundary-ns 8000000000 --output scratch/checkpoint.json
python -m marketlab resume --checkpoint scratch/checkpoint.json --output scratch/recovered
python -m marketlab resume --checkpoint scratch/checkpoint.json --changes '{"max_inventory":100000}' --output scratch/position-branch
```

The saved input includes the future recording. Prefix replay uses a horizon to keep future events unavailable to strategies. A branch changes order-entry delay or maximum inventory at `boundary + 1 ns`; inputs and decisions at or before the boundary are preserved. The API exposes the same workflows with checkpoint and branch endpoints. A comparison is a counterfactual under fixed observed market data, not a prediction of real market reaction.

## Fault model

`inject_faults` can drop every Nth input, duplicate every Nth stream input, add deterministic delay, add seeded uniform integer jitter, or remove messages in a specified partition interval. The index refers to the original normalized input, including snapshots. Snapshots are retained; only public trades and depth updates are selected for dropping/duplication/delay.

Each action records the original input index, receipt time, new availability time when applicable and action type. Depth loss emits an explicit invalid-feed event. Exchange sequence IDs and trade IDs are preserved. Events are stably sorted by availability time; no strategy sees delayed information before that time. Duplicate depth updates do not reset modeled liquidity, and duplicate public trade IDs do not fill twice.

The fault generator does not invent a recovery snapshot. A later recorded snapshot and bridge can restore the feed; otherwise the session remains invalid. The audit reports this state rather than silently repairing missing information.

## Paper streaming

The shadow reference accepts normalized JSONL from a file or stdin. It groups equal receipt timestamps and only admits a completed timestamp group once a later timestamp arrives, or at EOF. It rejects out-of-order availability. Each prefix uses the same C++ execution adapter, reservations and accounting as offline backtesting. Previously emitted execution records must remain an identical prefix of the next run.

This approach deliberately pays O(n²) replay cost to demonstrate correctness parity for small streams. It is not a throughput-optimized live trading gateway. Public raw collection and normalization remain separate, inspectable steps.

## Feature definitions

Market features use a trailing five-second receipt-time window by default. Trade VWAP is quantity-weighted. Spread and top-five-level imbalance require a synchronized, uncrossed book. Volatility is the population standard deviation of successive log midpoint changes at recorded event times; it is not annualized or sampled at fixed intervals.

Historical VaR and expected shortfall use the empirical loss distribution from those returns, default 95% confidence and at least 20 samples. Expected shortfall averages observed losses at or beyond the selected quantile. Insufficient-history states return null estimates; invalid feed intervals return stale status. These analytics run outside order admission.
