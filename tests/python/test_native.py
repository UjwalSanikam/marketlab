import json
from pathlib import Path

import pytest

native = pytest.importorskip("marketlab._native")
from marketlab.strategies import TWAP


FIXTURE = Path(__file__).resolve().parents[2] / "data/fixtures/calibration_fixture_norm.jsonl"


def test_python_twap_uses_incremental_fills_and_conserves():
    config = native.Config()
    config.starting_cash = 10**12
    engine = native.Engine(config)
    engine.load_jsonl(FIXTURE.read_text())
    strategy = TWAP(25000, 10000, 1_000_000_000)
    engine.set_strategy(strategy)
    result = engine.run()
    p = result["report"]["performance"]
    assert p["final_inventory"] - p["initial_inventory"] == 25000
    assert result["report"]["conservation"]["cash_conserved"]
    assert strategy.filled == 25000
    with pytest.raises(RuntimeError, match="single-use"):
        engine.run()


def test_native_strategy_no_lookahead_with_delivery_delay():
    seen = []
    class Observer(native.Strategy):
        def on_start(self, now, context):
            seen.append(("start", now))
        def on_market_data(self, now, observation, context):
            assert now >= observation.timestamp + 50_000_000
            seen.append(("observation", now, observation.timestamp, observation.source_update_id))
        def on_execution_report(self, now, report, context):
            pass
    config = native.Config()
    config.latencies.market_data_delay = 50_000_000
    engine = native.Engine(config)
    engine.load_jsonl(FIXTURE.read_text())
    engine.set_strategy(Observer())
    result = engine.run()
    assert seen[0][0] == "start"
    assert len(seen) > 2
    assert result["report"]["orders_and_fills"]["orders_submitted"] == 0


def test_partial_sweep_reports_incremental_quantity():
    observed_fills = []
    class Sweep(native.Strategy):
        def on_start(self, now, context):
            self.sent = False
        def on_market_data(self, now, observation, context):
            if observation.mid_price is not None and not self.sent:
                self.sent = True
                context.submit_order(native.Side.BUY, native.OrderType.LIMIT, 110, 7, native.TimeInForce.IOC)
        def on_execution_report(self, now, report, context):
            if report.type == native.ReportType.TRADE:
                observed_fills.append(report.filled_quantity)
    config = native.Config()
    config.starting_inventory = 0
    config.starting_cash = 10000
    engine = native.Engine(config)
    engine.load_jsonl('\n'.join(json.dumps(e) for e in [
        {"type":"SNAPSHOT","time":1,"last_update_id":10,"bids":[[99,20]],"asks":[[101,3],[102,4]]},
        {"type":"DEPTH_UPDATE","time":2,"U":11,"u":11,"bids":[],"asks":[]},
    ]))
    engine.set_strategy(Sweep())
    result = engine.run()
    assert observed_fills == [3, 4]
    assert result["report"]["orders_and_fills"]["fill_rate_orders_pct"] == 100
    assert result["report"]["performance"]["final_inventory"] == 7
