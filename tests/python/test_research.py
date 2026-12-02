import json
from pathlib import Path

import pytest

from marketlab.analytics import features, historical_risk
from marketlab.research import Core, canonical, inject_faults, read_events, validate_options
from marketlab.store import Store
from marketlab.streaming import publish_pending, validate_envelope


FIXTURE = Path(__file__).resolve().parents[2] / "data/fixtures/calibration_fixture_norm.jsonl"


@pytest.fixture
def core():
    return Core()


def test_equity_profit_and_fee_reconciliation(core, tmp_path):
    report = core.run(FIXTURE, tmp_path / "run")
    p = report["performance"]
    assert p["net_pnl"] == p["ending_equity"] - p["starting_equity"]
    assert p["gross_pnl"] == p["net_pnl"] + p["total_fees_paid"]
    assert p["realized_pnl"] + p["unrealized_pnl"] == p["net_pnl"]
    assert 0 <= report["orders_and_fills"]["fill_rate_orders_pct"] <= 100


def test_initial_inventory_is_not_profit(core, tmp_path):
    report = core.run(FIXTURE, tmp_path / "hold", {"quote_size": 0})
    p = report["performance"]
    assert p["total_fees_paid"] == 0
    assert abs(p["net_pnl"]) < p["starting_equity"] // 10
    assert p["net_pnl"] == p["ending_equity"] - p["starting_equity"]


def test_checkpoint_recovers_and_branch_preserves_prefix(core, tmp_path):
    baseline = tmp_path / "baseline"
    core.run(FIXTURE, baseline)
    checkpoint = tmp_path / "checkpoint.json"
    core.checkpoint(FIXTURE, checkpoint, 8_000_000_000)
    core.resume(checkpoint, tmp_path / "recovered")
    core.resume(checkpoint, tmp_path / "branch", {"oe_delay_ns": 50_000_000})
    for name in ("events.jsonl", "fills.jsonl", "state.json", "report.json"):
        assert (baseline / name).read_bytes() == (tmp_path / "recovered" / name).read_bytes()
    def prefix(path):
        return [json.loads(line) for line in path.read_text().splitlines() if json.loads(line)["time"] <= 8_000_000_000]
    assert prefix(baseline / "fills.jsonl") == prefix(tmp_path / "branch/fills.jsonl")


def test_checkpoint_tamper_is_rejected(core, tmp_path):
    checkpoint = tmp_path / "checkpoint.json"
    core.checkpoint(FIXTURE, checkpoint, 8_000_000_000)
    saved = json.loads(checkpoint.read_bytes())
    saved["options"]["starting_cash"] = 0
    checkpoint.write_bytes(canonical(saved))
    with pytest.raises(ValueError, match="checksum"):
        core.resume(checkpoint, tmp_path / "tampered")


def test_faults_repeat_and_preserve_source_identity():
    events = read_events(FIXTURE)
    a, audit_a = inject_faults(events, seed=17, jitter_ns=1000, duplicate_every=3, drop_every=2)
    b, audit_b = inject_faults(events, seed=17, jitter_ns=1000, duplicate_every=3, drop_every=2)
    assert a == b and audit_a == audit_b
    assert any(e["type"] == "FEED_STATUS" and e["status"] == "INVALID" for e in a)
    assert all(e["time"] <= f["time"] for e, f in zip(a, a[1:]))
    assert any(x["action"] == "DELAY" for x in audit_a)


def test_duplicate_depth_and_trade_do_not_change_fills(core, tmp_path):
    original = core.run(FIXTURE, tmp_path / "original")
    events, _ = inject_faults(read_events(FIXTURE), duplicate_every=1)
    dataset = tmp_path / "duplicate.jsonl"
    dataset.write_bytes(b"".join(canonical(e) for e in events))
    duplicated = core.run(dataset, tmp_path / "duplicates")
    assert original["performance"] == duplicated["performance"]
    assert original["orders_and_fills"] == duplicated["orders_and_fills"]


def test_store_projection_crash_rolls_back(core, tmp_path):
    store = Store(tmp_path)
    run_id = store.create(FIXTURE)
    store.execute(run_id, core)
    envelope = store.journal(run_id)[0]
    with pytest.raises(RuntimeError, match="Injected crash"):
        store.project("test", envelope, crash_before_checkpoint=True)
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM projections").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0] == 0
    assert store.project("test", envelope)
    assert not store.project("test", envelope)
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM projections").fetchone()[0] == 1
        assert db.execute("SELECT seq FROM checkpoints").fetchone()[0] == envelope["seq"]


def test_worker_recovery_and_input_integrity(core, tmp_path):
    store = Store(tmp_path)
    run_id = store.create(FIXTURE)
    with store.connect() as db:
        db.execute("UPDATE runs SET status='running' WHERE id=?", (run_id,))
    assert store.recover() == 1
    assert store.get(run_id)["status"] == "interrupted"
    store.execute(run_id, core)
    assert store.get(run_id)["status"] == "completed"
    with pytest.raises(ValueError):
        store.execute(run_id, core)
    tampered = store.create(FIXTURE)
    (store.folder(tampered) / "input.jsonl").write_text("{}")
    with pytest.raises(ValueError, match="checksum"):
        store.execute(tampered, core)
    assert store.get(tampered)["status"] == "failed"


def test_publisher_marks_only_acknowledged_messages(core, tmp_path):
    store = Store(tmp_path)
    run_id = store.create(FIXTURE)
    store.execute(run_id, core)
    class Producer:
        def __init__(self, failure=False):
            self.callbacks, self.failure = [], failure
        def produce(self, topic, key, value, on_delivery):
            validate_envelope(json.loads(value))
            self.callbacks.append(on_delivery)
        def poll(self, timeout):
            pass
        def flush(self, timeout):
            for callback in self.callbacks:
                callback("unavailable" if self.failure else None, None)
            return 0
    with pytest.raises(RuntimeError, match="delivery failed"):
        publish_pending(store, Producer(True))
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM outbox WHERE published=1").fetchone()[0] == 0
    count = publish_pending(store, Producer())
    assert count == len(store.journal(run_id))
    assert publish_pending(store, Producer()) == 0


@pytest.mark.parametrize("options", [{"oe_delay_ns": -1}, {"quote_size": True}, {"queue_pct": 101}, {"maker_fee": 10001}, {"input": "bad"}, {"strategy_mode": "bad"}])
def test_option_validation(options):
    with pytest.raises(ValueError):
        validate_options(options)


def test_features_and_risk_invalid_intervals():
    events = read_events(FIXTURE)
    rows = features(events)
    assert rows and rows[0]["valid"] is False
    assert rows[0]["vwap"] is None
    invalid = features(events + [{"type": "FEED_STATUS", "time": events[-1]["time"] + 1, "status": "INVALID", "reason": "partition"}])[-1]
    assert invalid["mid"] is None and invalid["risk"]["status"] == "STALE"
    assert historical_risk([.1] * 4)["status"] == "INSUFFICIENT_HISTORY"
    risk = historical_risk([-.01] * 20)
    assert risk["var"] == pytest.approx(.01)
    assert risk["expected_shortfall"] == pytest.approx(.01)


def test_core_rejects_malformed_normalized_records(core, tmp_path):
    malformed = tmp_path / "malformed.jsonl"
    malformed.write_text('{"type":"PUBLIC_TRADE","time":1,"price":-1,"qty":4,"trade_id":1,"taker_side":"BUY"}\n')
    with pytest.raises(RuntimeError, match="Invalid public trade"):
        core.run(malformed, tmp_path / "failed")


def test_demo_can_repeat_in_existing_directory(core, tmp_path):
    from marketlab.cli import demo
    first = demo(core, FIXTURE, tmp_path)
    second = demo(core, FIXTURE, tmp_path)
    assert first == second
    assert second["idempotent_projection"]
