# Measured book comparison

Measured on 2026-12-02; seed 42; three repeats per workload and engine.

Environment: Windows-11-10.0.26300-SP0; Intel64 Family 6 Model 198 Stepping 2, GenuineIntel.

Compiler: Clang 23.1.4 (https://github.com/llvm/llvm-project.git 7a941dfb2877a0b8cf30323fefa85ad019e0b0f5). Release build, one writer, 2,000-command warmup in a separate book. Engine order alternates between repeats.

| Workload | Engine | Median commands/s | Median p99 service (ns) | Fixed level + pool storage (bytes) |
| --- | --- | ---: | ---: | ---: |
| dense | map | 6,607,030 | 300 | 0 |
| dense | ladder | 3,918,160 | 2,000 | 19,342,224 |
| sparse | map | 5,150,180 | 300 | 0 |
| sparse | ladder | 3,586,800 | 2,000 | 19,342,224 |
| deep | map | 5,523,820 | 300 | 0 |
| deep | ladder | 3,985,330 | 1,900 | 19,342,224 |
| cancel_heavy | map | 8,527,620 | 200 | 0 |
| cancel_heavy | ladder | 8,255,870 | 200 | 19,342,224 |
| sweep_heavy | map | 8,258,050 | 200 | 0 |
| sweep_heavy | ladder | 7,322,680 | 300 | 19,342,224 |

Raw inputs are seeded and checksummed. Every repeat verifies the complete event-output hash across both engines. These measurements include matching and event-vector operations, and exclude input generation, book construction, event hashing, networking and persistence.

The ladder supports integer prices 1 through 20,000, uses a bitmap to skip empty levels, and recycles FIFO nodes from two preallocated 8 MiB arenas. Out-of-range orders throw before mutation; arena exhaustion throws without falling back to the heap. Order indexes, lifecycle history and output vectors still allocate. Map storage is dynamic: zero in the fixed-storage column does not mean zero memory use.

Open-loop results use independently scheduled 1,000 ns arrivals (1 million offered commands/s). End-to-end latency includes generator lateness and backlog; all arrivals are processed, including late arrivals. This is a busy-wait, in-process load test, not gateway latency. Raw files include p50/p95/p99/p99.9 service times, p99 arrival-to-completion time, achieved throughput, lateness and output hashes.

The desktop process is not CPU-pinned. Timer granularity, scheduling and allocation affect the tails; some service samples are at or below timer resolution. Three repeats describe these runs, not a confidence interval or a production throughput guarantee. Total RSS and cross-platform comparisons have not been measured.

Reproduce: `python benchmarks/measure.py --count 50000`. Raw evidence: [service](../experiments/results/benchmark-service.json), [open loop](../experiments/results/benchmark-openloop.json).
