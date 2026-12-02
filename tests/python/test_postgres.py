"""Real database crash/restart test. Set MARKETLAB_TEST_DSN to opt in."""
import os
from pathlib import Path
import uuid

import pytest

from marketlab.research import canonical, digest
from marketlab.streaming import project_postgres


@pytest.mark.skipif(not os.environ.get("MARKETLAB_TEST_DSN"), reason="Requires the Compose TimescaleDB service")
def test_database_effects_and_offsets_are_atomic():
    import psycopg
    run_id = uuid.uuid4().hex
    envelope = {"schema_version": "marketlab.journal.v1", "run_id": run_id,
                "instrument": "BTCUSDT", "seq": 1, "source": "fills.jsonl",
                "payload": {"event": "REPORT", "type": "TRADE", "time": 123, "fill_qty": 7}}
    envelope["event_id"] = digest(canonical(envelope))
    topic = "test-" + run_id
    with psycopg.connect(os.environ["MARKETLAB_TEST_DSN"], autocommit=True) as connection:
        with pytest.raises(RuntimeError, match="Injected crash"):
            project_postgres(connection, envelope, topic, 0, 0, crash=True)
        assert connection.execute("SELECT count(*) FROM event_ids WHERE event_id=%s", (envelope["event_id"],)).fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM consumer_offsets WHERE topic=%s", (topic,)).fetchone()[0] == 0
        assert project_postgres(connection, envelope, topic, 0, 0)
    # New connection models a process restart after database commit but before Kafka commit.
    with psycopg.connect(os.environ["MARKETLAB_TEST_DSN"], autocommit=True) as connection:
        assert not project_postgres(connection, envelope, topic, 0, 0)
        assert connection.execute("SELECT count(*) FROM journal WHERE event_id=%s", (envelope["event_id"],)).fetchone()[0] == 1
        assert connection.execute("SELECT next_offset FROM consumer_offsets WHERE topic=%s", (topic,)).fetchone()[0] == 1
