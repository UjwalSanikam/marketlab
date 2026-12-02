import asyncio
import json
import time
import subprocess

import pytest

from marketlab.capture import MarketDataCollector


def test_capture_buffers_during_snapshot_and_writes_in_sequence(monkeypatch, tmp_path):
    import marketlab.capture as capture
    import websockets
    class Socket:
        def __init__(self):
            self.index = 0
        async def recv(self):
            await asyncio.sleep(.002)
            self.index += 1
            return json.dumps({"data": {"e": "depthUpdate", "E": 1, "U": self.index, "u": self.index, "b": [], "a": []}})
    class Connection:
        async def __aenter__(self):
            return Socket()
        async def __aexit__(self, *args):
            pass
    def snapshot(symbol):
        time.sleep(.025)
        return {"lastUpdateId": 1, "bids": [["100.00", "1.00000"]], "asks": [["101.00", "1.00000"]]}
    monkeypatch.setattr(websockets, "connect", lambda *a, **k: Connection())
    monkeypatch.setattr(capture, "fetch_rest_snapshot", snapshot)
    output = tmp_path / "capture.jsonl"
    collector = MarketDataCollector(output_file=str(output), duration_sec=2, max_messages=20)
    asyncio.run(collector.run())
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert rows[-1]["record_type"] == "SESSION_END"
    assert [r["capture_seq"] for r in rows] == sorted(r["capture_seq"] for r in rows)
    snapshot_index = next(i for i, r in enumerate(rows) if r["record_type"] == "SNAPSHOT")
    assert any(r["record_type"] == "STREAM_MESSAGE" for r in rows[:snapshot_index])
    assert collector.messages_received == 20


def test_capture_disk_failure_propagates_without_hanging(monkeypatch, tmp_path):
    collector = MarketDataCollector(output_file=str(tmp_path / "capture.jsonl"), duration_sec=.01, buffer_size=1)
    def fail(record):
        raise OSError("disk full")
    monkeypatch.setattr(collector, "write_record", fail)
    async def run():
        with pytest.raises(OSError, match="disk full"):
            await asyncio.wait_for(collector.run(), timeout=1)
    asyncio.run(run())


@pytest.mark.parametrize("kwargs", [{"buffer_size": 0}, {"duration_sec": -1}, {"max_messages": 0}])
def test_capture_rejects_unbounded_or_invalid_configuration(kwargs):
    with pytest.raises(ValueError):
        MarketDataCollector(**kwargs)


def test_cpp_capture_wrapper_preserves_arguments_without_a_shell(tmp_path):
    from marketlab.research import Core
    marker = tmp_path / "capture side effect.txt"
    result = subprocess.run([str(Core().executable), "capture", "--output", str(marker), "--help"], capture_output=True, text=True)
    assert result.returncode == 0 and "--buffer-size" in result.stdout
    assert not marker.exists()
