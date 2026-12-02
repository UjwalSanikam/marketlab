# Operations and recovery

## Local runtime

Run `python -m uvicorn marketlab.api:app --host 127.0.0.1 --port 8000 --workers 1` from the repository. `MARKETLAB_BIN`, `MARKETLAB_RUNS` and `MARKETLAB_DATASETS` select the core executable, local run directory and allowed dataset directory.

The API accepts typed/validated core options and launches the executable with an argument list. Dataset names must resolve directly inside the configured dataset directory. Artifact access uses an allowlist. The development API has no authentication; the provided configuration binds host ports to loopback.

Run states are `queued`, `running`, `completed`, `failed` and `interrupted`. At single-worker startup, abandoned `running` rows become `interrupted`. Retry uses the immutable saved input and settings. The input checksum is checked before execution. Artifacts can be partial after failure; the API exposes them only after a successful completion transaction.

The SQLite database uses WAL and full synchronous commits. Completing a run and inserting its outbox records is one transaction. A failed or interrupted run publishes no partial analytics journal. The journal is a **post-run research projection**, ordered by exported input records, execution records, final state and report. Its sequence is not an exchange order-priority sequence. Native matching remains in-memory; this release does not implement a durable network order-entry gateway.

## Service stack

`docker compose up --build -d --wait` builds the local image and starts API, Kafka, TimescaleDB, publisher, consumer, Prometheus and Grafana. Named volumes preserve run storage, broker data, database data and dashboards across ordinary restarts. `docker compose down` stops services without deleting those volumes.

The publisher reads the durable outbox. Records use the run ID as their Kafka key, preserving order within each run. An outbox row is marked published only after a delivery acknowledgement. A crash between broker acknowledgement and the local commit can resend the record.

Both development clients explicitly provision the journal topic before subscribing or publishing, tolerating concurrent creation. This avoids a consumer exiting on a fresh broker before the first publication. The consumer validates the envelope checksum. A PostgreSQL transaction inserts the global event identity, the time-series journal record, any report projection and the consumer checkpoint. The Kafka offset is committed afterward. Redelivery after a crash finds the existing event identity and does not duplicate projection effects.

The TimescaleDB image is pinned to 2.32.1 and its manifest digest. Earlier releases failed background jobs with PostgreSQL 17.12; the fix and compatibility requirement are documented in the [vendor release notes](https://github.com/timescale/timescaledb/releases/tag/2.32.1). The native test confirmed the corrected version no longer logs that maintenance error.

TimescaleDB partitions the journal on integer simulated nanoseconds. Its primary key includes the partition column. A separate ordinary `event_ids` table enforces identity uniqueness across all chunks. Wall-clock receipt telemetry is stored separately from deterministic payloads. Retention of `event_ids` must cover any replayable broker data; this release does not automatically prune it.

The Compose setup is a single-node development environment. It is not a replicated production service or an authenticated multi-user control plane. Grafana and database passwords are explicit local defaults documented in the README.

## Verification

With Docker running:

```text
python infra/verify_services.py
```

This submits a run through HTTP, waits for its report in TimescaleDB, restarts the consumer, rewinds the Kafka group and checks that redelivery does not add journal rows. The separate database test injects failure between projection and checkpoint, then opens a new connection and redelivers after commit:

```powershell
$env:MARKETLAB_TEST_DSN = 'postgresql://marketlab:marketlab@localhost:5432/marketlab'
python -m pytest tests/python/test_postgres.py -q
```

GitHub Actions defines correctness, Linux sanitizers and service jobs that run on pushes and pull requests. Check [the repository's Actions page](https://github.com/UjwalSanikam/marketlab/actions) for current remote results. The local verification evidence describes the checks run on this Windows machine and is separate from those workflow results.

### Native verification without Docker

`scripts/verify_native_services.py` accepts unpacked PostgreSQL (with TimescaleDB installed inside that portable distribution), Kafka and a JDK. It creates a unique scratch directory, starts hidden local-only child processes, runs the full Python suite with a real database, exercises HTTP-to-database delivery and forced Kafka redelivery, and stops all children in `finally`. It neither installs a system service nor changes an existing database.

```powershell
python scripts/verify_native_services.py --postgres-root scratch/native-services/postgresql/pgsql --kafka-root scratch/native-services/kafka_2.13-4.2.1 --java-home scratch/native-services/jdk/jdk-21.0.13.1+2
```

Omit the Kafka and Java arguments for the database-backed Python suite alone. Each run saves its logs and `verification.json` under `scratch/native-verification/`. The portable dependencies and scratch data are ignored by Git. Normal startup/shutdown and the deliberate consumer kill may produce connection-closed or administrator-shutdown messages; these differ from a failing database job.

Native dashboard verification is available separately:

```powershell
python scripts/verify_monitoring.py --postgres-root scratch/native-services/postgresql/pgsql --prometheus-binary scratch/native-services/prometheus/prometheus-3.7.3.windows-amd64/prometheus.exe --grafana-root scratch/native-services/grafana/grafana-12.3.0
```

This starts an isolated database, API, Prometheus and Grafana; provisions the repository's seven-panel dashboard; verifies metrics scraping and both Grafana data-source queries; then stops every child. Logs and results are saved under `scratch/native-monitoring/`. It uses local temporary ports and does not alter an existing Grafana installation.

## Monitoring

`/health` checks the API and presence of the core executable. `/metrics` reports run states, unpublished outbox backlog, local projection count, and recent runs' net P&L, inventory, drawdown and final feed validity. Grafana also queries completed reports from PostgreSQL. This is research/run-level monitoring; it does not expose per-order gateway latency or claim an independently measured Kafka lag SLO.

Fault and capture errors invalidate reconstructed feed state. A fresh snapshot plus a bridging depth update is required before public-feed-dependent fills resume. A configured drawdown breach requests cancellation of resting orders and rejects subsequent orders; cancellation still follows simulated order-entry delay. There is no automatic liquidation.
