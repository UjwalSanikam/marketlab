# Delivery evidence and remaining verification

Local verification date: 2026-12-02. Environment: Windows 11 x64, LLVM-MinGW Clang 23.1.4, Ninja, Python 3.13.14 and the checked-in dependency lock.

| Original delivery area | Implemented evidence | Local verification |
| --- | --- | --- |
| Exchange core | Map matcher, simple reference, command/event serialization, checked arithmetic, FIFO/IOC/GTC and benchmark CLI | CTest matching and regression suites pass |
| Integrated experiment | Virtual clock, four latency legs, market maker, cash/inventory reservations, ledger and conservation | Simulation suite passes; repeated canonical outputs match |
| Market data | Public Binance collector, concurrent snapshot buffering, exact decimal normalization, sequence/invalid-feed checks and historical adapter | Live capture of 100 public messages, valid reconstruction and paper backtest pass; zero-fee comparison reconciles exactly |
| Backtesting | Fees, equity-change P&L, fill rates, drawdown halt, markouts, chronological calibration/holdout and execution-model scenarios | Backtest suite and Python reconciliation tests pass |
| Python research | Compiled callback boundary, TWAP, isolated-process sweeps, feature/risk analytics, JSON/Parquet export | Native tests, demo and Parquet export pass |
| API and persistence | FastAPI run/artifact/journal/checkpoint/branch endpoints, resumable WebSocket, SQLite registry/outbox and recovery | API, checksum, retry, duplicate delivery and crash-rollback tests pass |
| Streaming and operations | Kafka publisher, TimescaleDB transactional consumer, Compose, Prometheus, Grafana and restart scripts | Real native API → Kafka → TimescaleDB delivery and forced-redelivery restart pass; 85 projected records remain unique |
| Monitoring | Prometheus scrape configuration and seven-panel provisioned Grafana dashboard | Native Prometheus scrape, dashboard provisioning, PostgreSQL query and Prometheus query through Grafana all pass |
| Distinctive research features | Replay-based historical checkpoints, controlled delay/inventory branches and audited loss/duplication/jitter/partition experiments | Recovered outputs match uninterrupted outputs; controlled branches preserve the prefix |
| Performance study | Shared matcher algorithm, bitmap price ladder, bounded preallocated FIFO pools and open-loop comparison | 60,000 three-way differential commands pass; five workloads × two engines × three repeats measured |

## Commands actually run

```text
cmake --build build
ctest --test-dir build --output-on-failure
python -m pytest -q
python -m marketlab demo --output scratch/final-demo
python -m marketlab features --output scratch/features.parquet --parquet
python benchmarks/measure.py --count 50000
cmake -S . -B scratch/sanitized -G Ninja -DCMAKE_BUILD_TYPE=Debug -DMARKETLAB_SANITIZERS=ON -DMARKETLAB_STATIC=OFF
cmake --build scratch/sanitized
ctest --test-dir scratch/sanitized --output-on-failure
python scripts/verify_native_services.py --postgres-root scratch/native-services/postgresql/pgsql --kafka-root scratch/native-services/kafka_2.13-4.2.1 --java-home scratch/native-services/jdk/jdk-21.0.13.1+2
```

Six CTest executables pass in both Release and the Windows AddressSanitizer/UndefinedBehaviorSanitizer build, including 60,000 three-way matcher commands. Sanitizer checks halt on the first diagnostic. The Python suite passes **33 tests with the real database enabled**, including transaction rollback and duplicate recovery; without a database, 32 pass and one is skipped. A dependency emits a TestClient deprecation warning; it does not fail the suite.

Native service verification used PostgreSQL 17.12, TimescaleDB 2.32.1, Kafka 4.2.1 and Microsoft OpenJDK 21.0.13.1. The test provisions isolated local-only ports, submits a run through HTTP, waits for all 85 records to reach TimescaleDB, kills the consumer, waits for group inactivity, resets and verifies broker offsets, then restarts the consumer. Checkpoint timestamps confirm redelivery was processed, while journal row counts remain unchanged. Every child process is stopped afterward; no system service is installed.

The real integration run exposed and resolved a first-start topic-creation race. It also found the old TimescaleDB pin's background-worker incompatibility with PostgreSQL 17.12; the Compose image is now pinned to the verified vendor maintenance release and digest. See [operations](operations.md).

Saved evidence: [native pipeline](../experiments/results/native-services.json), [33-test real-database run](../experiments/results/python-real-database.json), [sanitizer test log](../experiments/results/asan-ubsan-results.txt), and [live capture/paper execution](../experiments/results/live-capture-verification.json). The live test sent no exchange orders.

Monitoring was verified with native Prometheus 3.7.3 and Grafana 12.3.0. The test used the repository's dashboard and provisioning files with local service addresses substituted, verified all seven panels were provisioned, observed the completed run in Prometheus, and executed both PostgreSQL and Prometheus data-source queries through Grafana. [Monitoring evidence](../experiments/results/monitoring.json) confirms success and process cleanup. This checks provisioning and data access; it does not claim a visual screenshot review.

The offline demo verifies bitwise repeatability, recovery equality and projection idempotence, and produces latency, queue-model, branch and fault comparisons. Its saved [comparison report](../experiments/results/demo-report.json) and [fault audit](../experiments/results/fault-audit.json) are included. Benchmark measurements and methodology are in [the report](benchmark_results.md); raw files live in `experiments/results/`.

## Gates requiring another environment

1. Docker image build and container-specific startup. Native application, Kafka, TimescaleDB, Prometheus and Grafana verification has passed.
2. Linux-specific build and sanitizer job. Windows ASan/UBSan checks have passed.

Docker and WSL are not installed on this machine, so these platform checks were not run locally. The repository's push/PR workflow runs them on GitHub; see [Actions](https://github.com/UjwalSanikam/marketlab/actions) for current remote results. Run `docker compose up --build -d --wait` and `python infra/verify_services.py` on a Docker-capable host, or use the native verification script with existing portable distributions.

## Deliberate implementation boundaries

The map implementation remains the default; the measured ladder does not outperform it generally. Its price range and node arenas are bounded. Indexes/history still allocate, so the project does not claim allocation-free order admission or SIMD acceleration.

Recovery reconstructs historical runtime state by replay; it is not constant-time callback deserialization or recovery of arbitrary Python/external process state. The paper-stream implementation is a correctness reference with quadratic replay cost. The journal distribution is post-run analytics; no durable external order-entry acknowledgement, production gateway RTT study, multi-venue trading or multi-asset risk implementation is claimed.
