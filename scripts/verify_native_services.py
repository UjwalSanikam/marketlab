"""Verify real PostgreSQL/TimescaleDB and optional Kafka/API services without Docker.

Accepts existing portable distributions; never installs a system service. All data
and logs go into a unique scratch directory and all child processes stop on exit.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request
import uuid

import psycopg

ROOT = Path(__file__).resolve().parents[1]
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait(predicate, description, required=(), seconds=90):
    deadline, last = time.monotonic() + seconds, None
    while time.monotonic() < deadline:
        for process in required:
            if process.poll() is not None:
                raise RuntimeError(f"Service exited {process.returncode}: {description}; inspect scratch logs")
        try:
            result = predicate()
            if result:
                return result
        except Exception as error:
            last = error
        time.sleep(.2)
    raise TimeoutError(f"{description}: {last}")


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-root", type=Path, required=True)
    parser.add_argument("--kafka-root", type=Path)
    parser.add_argument("--java-home", type=Path)
    parser.add_argument("--workdir", type=Path, default=ROOT / "scratch/native-verification")
    args = parser.parse_args()
    if bool(args.kafka_root) != bool(args.java_home):
        parser.error("Supply both --kafka-root and --java-home for the pipeline test")
    pgroot = args.postgres_root.resolve()
    suffix = ".exe" if os.name == "nt" else ""
    pgbin = pgroot / "bin"
    session = args.workdir.resolve() / uuid.uuid4().hex
    session.mkdir(parents=True)
    data = session / "postgres-data"
    processes, streams = [], []
    environment = dict(os.environ)
    environment["PATH"] = str(pgbin) + os.pathsep + environment.get("PATH", "")
    result = {"schema": "marketlab.native-verification.v1", "database_transactions": False, "pipeline_redelivery": None}

    def run(command, name, env=environment):
        completed = subprocess.run([str(x) for x in command], cwd=ROOT, env=env, capture_output=True,
                                   timeout=120, creationflags=NO_WINDOW)
        (session / (name + ".log")).write_bytes(completed.stdout + completed.stderr)
        if completed.returncode:
            raise RuntimeError(f"{name} failed ({completed.returncode}); inspect {session / (name + '.log')}")
        return completed.stdout.decode(errors="replace")

    def launch(command, name, env=environment):
        stream = (session / (name + ".log")).open("wb")
        streams.append(stream)
        process = subprocess.Popen([str(x) for x in command], cwd=ROOT, env=env, stdout=stream,
                                   stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        processes.append(process)
        return process

    postgres = None
    try:
        run([pgbin / ("initdb" + suffix), "-D", data, "-U", "marketlab", "-A", "trust", "-E", "UTF8", "--locale=C"], "initdb")
        pgport = free_port()
        postgres = launch([pgbin / ("postgres" + suffix), "-D", data, "-h", "127.0.0.1", "-p", pgport,
                           "-c", "shared_preload_libraries=timescaledb", "-c", "timescaledb.telemetry_level=off"], "postgres")
        admin_dsn = f"postgresql://marketlab@127.0.0.1:{pgport}/postgres?connect_timeout=1"
        def ready():
            with psycopg.connect(admin_dsn, autocommit=True) as connection:
                return connection.execute("SELECT 1").fetchone()[0]
        wait(ready, "PostgreSQL startup", [postgres])
        with psycopg.connect(admin_dsn, autocommit=True) as connection:
            connection.execute("CREATE DATABASE marketlab")
        dsn = f"postgresql://marketlab@127.0.0.1:{pgport}/marketlab?connect_timeout=2"
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute((ROOT / "infra/schema.sql").read_text())
            result["postgres_version"] = connection.execute("SELECT version()").fetchone()[0]
            result["timescaledb_version"] = connection.execute("SELECT extversion FROM pg_extension WHERE extname='timescaledb'").fetchone()[0]
            result["hypertable_created"] = bool(connection.execute("SELECT 1 FROM timescaledb_information.hypertables WHERE hypertable_name='journal'").fetchone())
        test_env = {**environment, "MARKETLAB_TEST_DSN": dsn}
        summary = run([sys.executable, "-m", "pytest", "-q"], "database-test", test_env)
        result["python_test_summary"] = summary.strip().splitlines()[-1]
        result["database_transactions"] = True
        print("Real TimescaleDB schema and database crash/redelivery checks passed", flush=True)

        if args.kafka_root:
            from confluent_kafka import ConsumerGroupState, ConsumerGroupTopicPartitions, TopicPartition
            from confluent_kafka.admin import AdminClient
            kafkaroot, javahome = args.kafka_root.resolve(), args.java_home.resolve()
            java = javahome / "bin" / ("java" + suffix)
            classpath = str(kafkaroot / "libs" / "*")
            broker, controller = free_port(), free_port()
            while controller == broker:
                controller = free_port()
            config = session / "kafka.properties"
            settings = {"process.roles": "broker,controller", "node.id": 1,
                        "controller.quorum.voters": f"1@127.0.0.1:{controller}",
                        "listeners": f"PLAINTEXT://127.0.0.1:{broker},CONTROLLER://127.0.0.1:{controller}",
                        "advertised.listeners": f"PLAINTEXT://127.0.0.1:{broker}",
                        "listener.security.protocol.map": "PLAINTEXT:PLAINTEXT,CONTROLLER:PLAINTEXT",
                        "controller.listener.names": "CONTROLLER", "inter.broker.listener.name": "PLAINTEXT",
                        "log.dirs": (session / "kafka-data").as_posix(), "num.partitions": 1,
                        "offsets.topic.replication.factor": 1, "transaction.state.log.replication.factor": 1,
                        "transaction.state.log.min.isr": 1, "group.initial.rebalance.delay.ms": 0}
            config.write_text("".join(f"{key}={value}\n" for key, value in settings.items()), encoding="utf-8")
            cluster = base64.urlsafe_b64encode(uuid.uuid4().bytes).decode().rstrip("=")
            run([java, "-cp", classpath, "kafka.tools.StorageTool", "format", "-t", cluster, "-c", config], "kafka-format")
            kafka = launch([java, "-Xms128m", "-Xmx512m", "-cp", classpath, "kafka.Kafka", config], "kafka")
            bootstrap = f"127.0.0.1:{broker}"
            admin = AdminClient({"bootstrap.servers": bootstrap, "log_level": 0})
            wait(lambda: bool(admin.list_topics(timeout=1).brokers), "Kafka startup", [postgres, kafka])
            apiport = free_port()
            api_env = {**environment, "MARKETLAB_RUNS": str(session / "runs"),
                       "MARKETLAB_DATASETS": str(ROOT / "data/fixtures"),
                       "MARKETLAB_BIN": str(ROOT / "build" / ("marketlab" + suffix))}
            api = launch([sys.executable, "-m", "uvicorn", "marketlab.api:app", "--host", "127.0.0.1", "--port", apiport, "--workers", "1"], "api", api_env)
            base = f"http://127.0.0.1:{apiport}"
            def request(path, payload=None):
                data = json.dumps(payload).encode() if payload is not None else None
                with urllib.request.urlopen(urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"}), timeout=5) as response:
                    return json.load(response)
            wait(lambda: request("/health")["status"] == "ok", "API startup", [api])
            publisher = launch([sys.executable, "-m", "marketlab.streaming", "publish", "--runs", session / "runs", "--bootstrap", bootstrap], "publisher")
            consumer_args = [sys.executable, "-m", "marketlab.streaming", "consume", "--bootstrap", bootstrap, "--dsn", dsn]
            consumer = launch(consumer_args, "consumer")
            run_id = request("/runs", {})["id"]
            def completed_run():
                item = request("/runs/" + run_id)
                if item["status"] == "failed":
                    raise RuntimeError(item["error"])
                return item["status"] == "completed"
            wait(completed_run, "API run completion", [api, publisher, consumer])
            with psycopg.connect(dsn, autocommit=True) as connection:
                wait(lambda: connection.execute("SELECT 1 FROM run_metrics WHERE run_id=%s", (run_id,)).fetchone(), "API to Kafka to TimescaleDB delivery", [api, publisher, consumer])
                before = connection.execute("SELECT count(*) FROM journal WHERE run_id=%s", (run_id,)).fetchone()[0]
                checkpoint = connection.execute("SELECT max(updated_at) FROM consumer_offsets WHERE topic='marketlab.journal'").fetchone()[0]
                stop(consumer)
                def rewind():
                    group = admin.describe_consumer_groups(["marketlab-projection-v1"])["marketlab-projection-v1"].result(timeout=5)
                    if group.state != ConsumerGroupState.EMPTY:
                        return False
                    futures = admin.alter_consumer_group_offsets([ConsumerGroupTopicPartitions("marketlab-projection-v1", [TopicPartition("marketlab.journal", 0, 0)])])
                    changed = futures["marketlab-projection-v1"].result(timeout=5)
                    for partition in changed.topic_partitions:
                        if partition.error:
                            raise RuntimeError(str(partition.error))
                    saved = admin.list_consumer_group_offsets([ConsumerGroupTopicPartitions("marketlab-projection-v1", [TopicPartition("marketlab.journal", 0)])])["marketlab-projection-v1"].result(timeout=5)
                    if any(partition.offset != 0 for partition in saved.topic_partitions):
                        return False
                    return True
                wait(rewind, "Kafka group inactivity and rewind", [kafka], seconds=90)
                replacement = launch(consumer_args, "consumer-restarted")
                wait(lambda: connection.execute("SELECT max(updated_at) FROM consumer_offsets WHERE topic='marketlab.journal'").fetchone()[0] > checkpoint,
                     "Forced redelivery after consumer restart", [replacement])
                after = connection.execute("SELECT count(*) FROM journal WHERE run_id=%s", (run_id,)).fetchone()[0]
                if before != after:
                    raise RuntimeError("Kafka redelivery duplicated database effects")
                result.update({"pipeline_redelivery": True, "projected_records": after, "run_id": run_id})
            result["java_version"] = run([java, "--version"], "java-version").splitlines()[0]
            result["kafka_distribution"] = kafkaroot.name
            print("API -> outbox -> Kafka -> TimescaleDB and forced-redelivery restart passed", flush=True)
    finally:
        # Stop clients first, then the broker, and shut down PostgreSQL cleanly.
        for process in reversed(processes):
            if process is not postgres:
                stop(process)
        if postgres is not None and postgres.poll() is None:
            try:
                run([pgbin / ("pg_ctl" + suffix), "stop", "-D", data, "-m", "fast", "-w", "-t", "10"], "postgres-stop")
            finally:
                stop(postgres)
        for stream in streams:
            stream.close()
        result["all_processes_stopped"] = all(p.poll() is not None for p in processes)
        (session / "verification.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print("Evidence: " + str(session / "verification.json"), flush=True)


if __name__ == "__main__":
    main()
