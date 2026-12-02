# MarketLab

MarketLab is a deterministic exchange simulator and trading research platform. It studies how latency, execution assumptions, feed failures and risk limits change fills and portfolio outcomes for one spot instrument.

The C++20 runtime contains the matching engine, scheduler, risk reservations, ledger, historical execution adapter and backtester. Python provides experiments, strategies, recovery, market features and a FastAPI control plane. Kafka distributes completed research journals to TimescaleDB; Prometheus and Grafana expose operational and research results.

This is a paper-trading research system. Historical fills are estimates under fixed observed market data, with explicit queue and impact assumptions.

## Build and verify

Prerequisites: Python 3.10+, CMake 3.20+, Ninja and GCC or Clang with C++20 and 128-bit integer support. The tested Windows toolchain is LLVM-MinGW. MSVC is not supported by the checked-arithmetic implementation.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.lock
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DMARKETLAB_BUILD_PYTHON=ON -DPython_EXECUTABLE="$((Get-Command python).Source)"
cmake --build build
ctest --test-dir build --output-on-failure
python -m pytest -q
python -m marketlab demo --output scratch/demo
```

On Linux, activate `.venv/bin/activate` and use `-DPython_EXECUTABLE="$(command -v python)"`. The core also builds without Python by omitting `MARKETLAB_BUILD_PYTHON`. Optional dependencies can be installed separately with `pip install -e '.[api,capture,dev]'` or `.[streaming,export]`.

The offline demo compares 1/10/50 ms order-entry latency and queue models, injects a feed gap, verifies duplicate projection handling, creates a checkpoint, reproduces the original result after recovery and branches to a different future delay. Outputs include canonical events, fills, state, reports, manifests and a comparison report.

Local verification on 2026-12-02: all six CTest suites pass in Release and under Windows ASan/UBSan. All 33 Python tests pass with a real TimescaleDB instance. Live Binance capture, reconstruction, paper execution, native API → Kafka → TimescaleDB delivery, forced-redelivery restart, Prometheus scrape and Grafana dashboard/data-source checks pass. Docker container packaging and Linux-specific checks remain unverified because Docker and WSL are absent. See [validation](docs/validation.md).

## Research commands

```powershell
# Synthetic exchange and deterministic simulation
.\build\marketlab.exe demo
.\build\marketlab.exe sim --config data/demo_session.json --verify

# Normalize a raw capture, then backtest it
.\build\marketlab.exe reconstruct --input data/fixtures/valid_sync.jsonl --output scratch/normalized.jsonl
python -m marketlab run --input data/fixtures/calibration_fixture_norm.jsonl --output scratch/backtest

# Chronological parameter selection and holdout validation
.\build\marketlab.exe calibrate --input data/fixtures/calibration_fixture_norm.jsonl --report-out scratch/calibration.json --verify

# Isolated C++ processes for a reproducible parameter sweep
python -m marketlab sweep --grid experiments/grid.json --workers 2 --output scratch/sweep

# Explicit loss, duplicates, availability delay, seeded jitter or network partition
python -m marketlab fault --drop-every 2 --duplicate-every 3 --seed 42 --output scratch/fault.jsonl

# Read-only market features, historical VaR and expected shortfall
python -m marketlab features --output scratch/features.json
python -m marketlab features --parquet --output scratch/features.parquet
```

Core options include all four latency legs, fees, initial balances, order quantity/notional limits, inventory cap, freshness limit, drawdown halt, queue position and aggressive impact. Run `marketlab backtest --help` and inspect [the backtest guide](docs/backtest_and_calibration.md).

Monetary values use integer **tick-lot units**: price ticks multiplied by quantity lots. With price scale 2 and quantity scale 5, one unit is 10^-7 USDT. Initial cash must use those same units. Net P&L is ending equity minus starting equity; fees enter once. Initial inventory is marked at the first valid midpoint, and the final valuation uses the last valid midpoint. Feed validity is reported separately.

## Checkpoints and controlled branches

```powershell
python -m marketlab checkpoint --boundary-ns 8000000000 --output scratch/checkpoint.json
python -m marketlab resume --checkpoint scratch/checkpoint.json --output scratch/recovered
python -m marketlab resume --checkpoint scratch/checkpoint.json --changes '{"oe_delay_ns":50000000}' --output scratch/branch
```

Recovery reconstructs the complete runtime by replaying the saved inputs and configuration, checks the prefix hashes and then continues. It requires the identical C++ binary. This is a replay-based checkpoint, not a constant-time deserialization of callbacks. Changes to order-entry delay or inventory cap apply strictly after the checkpoint boundary. See [recovery and faults](docs/recovery_and_faults.md).

## Python strategies and paper streams

Build the optional pybind11 module to implement `marketlab._native.Strategy`. Callbacks receive delivered observations, execution reports and a temporary order/cancel context. The context expires after the callback. `marketlab.strategies.TWAP` is an observation-driven IOC execution baseline; the default C++ strategy is an inventory-aware market maker with optional taker rebalancing.

```powershell
# Public capture: no exchange credentials or order-routing permissions
python -m marketlab.capture --duration 5 --output scratch/capture.jsonl

# Normalized JSONL IPC reference shadow engine; stdin is supported too
python -m marketlab.shadow --input data/fixtures/calibration_fixture_norm.jsonl
```

The shadow reference implementation replays each completed receipt-time prefix to share the exact C++ execution/risk logic. It rejects late inputs and emits paper reports. Its O(n²) replay cost makes it suitable for small correctness demonstrations, not sustained high-rate production feeds. Raw capture receives depth while REST synchronization is in flight; normalization releases buffered depth only when its snapshot becomes available.

## API and service stack

```powershell
python -m uvicorn marketlab.api:app --host 127.0.0.1 --port 8000 --workers 1
```

Open [API documentation](http://localhost:8000/docs). Submit `POST /runs` with `{"dataset":"calibration_fixture_norm.jsonl","options":{"oe_delay_ns":10000000}}`. Inspect run status, artifacts, its paginated journal, checkpoint and branch endpoints. The WebSocket `/runs/{id}/stream?after=0` streams persisted research records with resumable sequence IDs. Records become available after the run commits.

Run metadata and the outbox share a durable SQLite transaction. Interrupted runs can be retried; completed run inputs and artifacts have checksums. Use one API worker and keep the runs directory on a local filesystem.

```powershell
docker compose up --build -d --wait
python infra/verify_services.py
$env:MARKETLAB_TEST_DSN = 'postgresql://marketlab:marketlab@localhost:5432/marketlab'
python -m pytest tests/python/test_postgres.py -q
```

Services bind to loopback: API `8000`, Kafka `9092`, PostgreSQL `5432`, Prometheus `9090`, Grafana `3000`. Grafana login is `admin` / `marketlab`; the database uses `marketlab` / `marketlab`. These are local development defaults. See [operations](docs/operations.md) for recovery and service boundaries.

## Measured performance

```powershell
python benchmarks/measure.py --count 50000
```

The map book is the default. The alternative bitmap ladder supports prices 1–20,000 and preallocated FIFO-node pools. Both use the same matching algorithm and agree with a simple reference matcher across 60,000 generated commands. Benchmarks use five workloads, three repeats, full event-hash parity and an open-loop arrival mode. The measured ladder is slower on this machine; no general speedup is claimed. See the [benchmark report](docs/benchmark_results.md) and raw evidence in `experiments/results/`.

## Project map

| Area | Location |
| --- | --- |
| Matching, scheduler, ledger and risk | `include/marketlab/`, `src/` |
| Core CLI | `app/main.cpp` |
| Python boundary and strategies | `bindings/`, `python/marketlab/strategies.py` |
| Experiments and recovery | `python/marketlab/research.py`, `cli.py`, `shadow.py` |
| API, durable journal and distribution | `api.py`, `store.py`, `streaming.py` |
| Local service definitions | `compose.yaml`, `infra/` |
| Correctness, recovery and integration tests | `tests/`, `.github/workflows/ci.yaml` |
| Original blueprint and delivery status | [project plan](PROJECT_PLAN.md), [validation](docs/validation.md) |
