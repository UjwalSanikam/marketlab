"""Exercise API -> durable outbox -> Kafka -> TimescaleDB, then restart the consumer."""
import json
import subprocess
import time
import urllib.request

import psycopg
from confluent_kafka import ConsumerGroupState
from confluent_kafka.admin import AdminClient

DSN = "postgresql://marketlab:marketlab@localhost:5432/marketlab"


def wait(predicate, description, seconds=120):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.5)
    raise TimeoutError(description)


def request(path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    with urllib.request.urlopen(urllib.request.Request("http://localhost:8000" + path, data=data, headers={"Content-Type": "application/json"}), timeout=10) as response:
        return json.load(response)


run_id = request("/runs", {})["id"]
wait(lambda: request(f"/runs/{run_id}")["status"] == "completed", "Run did not complete")
with psycopg.connect(DSN, autocommit=True) as connection:
    wait(lambda: connection.execute("SELECT count(*) FROM run_metrics WHERE run_id=%s", (run_id,)).fetchone()[0], "Journal not projected")
    before = connection.execute("SELECT count(*) FROM journal WHERE run_id=%s", (run_id,)).fetchone()[0]
    checkpoint_before = connection.execute("SELECT max(updated_at) FROM consumer_offsets").fetchone()[0]
    subprocess.run(["docker", "compose", "restart", "consumer"], check=True)
    # Explicitly rewind the group to force redelivery after restart.
    subprocess.run(["docker", "compose", "stop", "consumer"], check=True)
    admin = AdminClient({"bootstrap.servers": "localhost:9092"})
    wait(lambda: admin.describe_consumer_groups(["marketlab-projection-v1"])["marketlab-projection-v1"].result(timeout=5).state == ConsumerGroupState.EMPTY,
         "Consumer group did not become inactive before rewind")
    subprocess.run(["docker", "compose", "exec", "-T", "kafka", "/opt/kafka/bin/kafka-consumer-groups.sh",
                    "--bootstrap-server", "kafka:29092", "--group", "marketlab-projection-v1", "--topic", "marketlab.journal",
                    "--reset-offsets", "--to-earliest", "--execute"], check=True)
    subprocess.run(["docker", "compose", "start", "consumer"], check=True)
    wait(lambda: connection.execute("SELECT max(updated_at) FROM consumer_offsets").fetchone()[0] > checkpoint_before,
         "Consumer did not process forced redelivery")
    after = connection.execute("SELECT count(*) FROM journal WHERE run_id=%s", (run_id,)).fetchone()[0]
    assert before == after, "Redelivery duplicated projection effects"
print("API, Kafka, TimescaleDB and consumer restart verification passed")
