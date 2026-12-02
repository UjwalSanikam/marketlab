"""At-least-once journal distribution; PostgreSQL effects and offsets commit together."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import time

from .research import canonical, digest
from .store import Store


def ensure_topic(bootstrap: str, topic: str) -> None:
    """Provision the local development journal before either client subscribes."""
    from confluent_kafka import KafkaError, KafkaException
    from confluent_kafka.admin import AdminClient, NewTopic
    admin = AdminClient({"bootstrap.servers": bootstrap})
    try:
        admin.create_topics([NewTopic(topic, num_partitions=1, replication_factor=1)], request_timeout=30)[topic].result(timeout=35)
    except KafkaException as error:
        if error.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
            raise


def validate_envelope(envelope: dict) -> None:
    if envelope.get("schema_version") != "marketlab.journal.v1":
        raise ValueError("Unsupported journal schema")
    content = dict(envelope)
    identity = content.pop("event_id", None)
    if digest(canonical(content)) != identity:
        raise ValueError("Journal content checksum mismatch")
    if type(content.get("seq")) is not int or content["seq"] < 1:
        raise ValueError("Invalid journal sequence")


def publish_pending(store: Store, producer, topic: str = "marketlab.journal", limit: int = 1000) -> int:
    with store.connect() as db:
        rows = db.execute("SELECT event_id,run_id,envelope FROM outbox WHERE published=0 ORDER BY run_id,seq LIMIT ?", (limit,)).fetchall()
    delivered, errors = [], []

    def callback(identity):
        def delivery(error, message):
            if error:
                errors.append(str(error))
            else:
                delivered.append(identity)
        return delivery

    for row in rows:
        validate_envelope(json.loads(row["envelope"]))
        while True:
            try:
                producer.produce(topic, key=row["run_id"].encode(), value=row["envelope"].encode(), on_delivery=callback(row["event_id"]))
                break
            except BufferError:
                producer.poll(.1)
        producer.poll(0)
    remaining = producer.flush(30)
    # Mark acknowledged records only. A crash before this transaction merely redelivers them.
    with store.connect() as db:
        db.executemany("UPDATE outbox SET published=1 WHERE event_id=?", [(identity,) for identity in delivered])
    if errors or remaining:
        raise RuntimeError(f"Kafka delivery failed: {errors}, outstanding={remaining}")
    return len(delivered)


def project_postgres(connection, envelope: dict, topic: str, partition: int, offset: int, *, crash: bool = False) -> bool:
    from psycopg.types.json import Jsonb
    validate_envelope(envelope)
    payload = envelope["payload"]
    sim_time = payload.get("time", payload.get("virtual_time_ns", payload.get("session", {}).get("end_time_ns", 0)))
    with connection.transaction():
        # A separate non-partitioned identity table enforces global uniqueness.
        inserted = connection.execute("INSERT INTO event_ids(event_id) VALUES(%s) ON CONFLICT DO NOTHING RETURNING event_id",
                                      (envelope["event_id"],)).fetchone() is not None
        if inserted:
            connection.execute("INSERT INTO journal(sim_time_ns,event_id,run_id,seq,source,envelope) VALUES(%s,%s,%s,%s,%s,%s)",
                               (sim_time, envelope["event_id"], envelope["run_id"], envelope["seq"], envelope["source"], Jsonb(envelope)))
            if envelope["source"] == "report.json":
                connection.execute("""INSERT INTO run_metrics(run_id,net_pnl,inventory,max_drawdown,feed_status,report)
                  VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(run_id) DO UPDATE SET
                  net_pnl=excluded.net_pnl,inventory=excluded.inventory,max_drawdown=excluded.max_drawdown,
                  feed_status=excluded.feed_status,report=excluded.report""",
                  (envelope["run_id"], payload["performance"]["net_pnl"], payload["performance"]["final_inventory"],
                   payload["drawdown"]["max_drawdown"], payload["session"]["final_feed_status"], Jsonb(payload)))
        if crash:
            raise RuntimeError("Injected crash between projection and checkpoint")
        connection.execute("""INSERT INTO consumer_offsets(topic,partition_id,next_offset) VALUES(%s,%s,%s)
          ON CONFLICT(topic,partition_id) DO UPDATE SET next_offset=GREATEST(consumer_offsets.next_offset,excluded.next_offset),updated_at=now()""",
          (topic, partition, offset + 1))
    return inserted


def consume(bootstrap: str, dsn: str, topic: str):
    from confluent_kafka import Consumer
    import psycopg
    consumer = Consumer({"bootstrap.servers": bootstrap, "group.id": "marketlab-projection-v1",
                         "enable.auto.commit": False, "auto.offset.reset": "earliest"})
    # Kafka offsets are hints; database identities and offsets are the durable boundary.
    consumer.subscribe([topic])
    try:
        with psycopg.connect(dsn, autocommit=True) as connection:
            while True:
                message = consumer.poll(1)
                if message is None:
                    continue
                if message.error():
                    raise RuntimeError(str(message.error()))
                project_postgres(connection, json.loads(message.value()), message.topic(), message.partition(), message.offset())
                consumer.commit(message=message, asynchronous=False)
    finally:
        consumer.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["publish", "consume"])
    parser.add_argument("--runs", type=Path, default=Path(os.environ.get("MARKETLAB_RUNS", "runs")))
    parser.add_argument("--bootstrap", default=os.environ.get("KAFKA_BOOTSTRAP", "localhost:9092"))
    parser.add_argument("--dsn", default=os.environ.get("DATABASE_URL", "postgresql://marketlab:marketlab@localhost:5432/marketlab"))
    parser.add_argument("--topic", default="marketlab.journal")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    ensure_topic(args.bootstrap, args.topic)
    if args.mode == "consume":
        consume(args.bootstrap, args.dsn, args.topic)
    else:
        from confluent_kafka import Producer
        producer = Producer({"bootstrap.servers": args.bootstrap, "enable.idempotence": True, "acks": "all"})
        store = Store(args.runs)
        while True:
            publish_pending(store, producer, args.topic)
            if args.once:
                return
            time.sleep(1)


if __name__ == "__main__":
    main()
