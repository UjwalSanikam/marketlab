CREATE EXTENSION IF NOT EXISTS timescaledb;
CREATE TABLE IF NOT EXISTS event_ids (
    event_id text PRIMARY KEY,
    inserted_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS journal (
    sim_time_ns bigint NOT NULL,
    event_id text NOT NULL,
    run_id text NOT NULL,
    seq bigint NOT NULL,
    source text NOT NULL,
    envelope jsonb NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (sim_time_ns, event_id)
);
SELECT create_hypertable('journal', 'sim_time_ns', chunk_time_interval => 86400000000000, if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS journal_run_seq ON journal(run_id,seq);
CREATE TABLE IF NOT EXISTS consumer_offsets (
    topic text NOT NULL,
    partition_id integer NOT NULL,
    next_offset bigint NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(topic,partition_id)
);
ALTER TABLE consumer_offsets ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();
CREATE TABLE IF NOT EXISTS run_metrics (
    run_id text PRIMARY KEY,
    net_pnl bigint NOT NULL,
    inventory bigint NOT NULL,
    max_drawdown bigint NOT NULL,
    feed_status text NOT NULL,
    report jsonb NOT NULL
);
