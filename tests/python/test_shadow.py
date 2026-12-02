from io import StringIO
from pathlib import Path
import json

import pytest

from marketlab.research import Core
from marketlab.shadow import shadow


def test_paper_shadow_matches_backtest_prefix(tmp_path):
    fixture = Path(__file__).resolve().parents[2] / "data/fixtures/calibration_fixture_norm.jsonl"
    output = StringIO()
    shadow(StringIO(fixture.read_text()), output, Core())
    rows = [json.loads(line) for line in output.getvalue().splitlines()]
    assert rows and all(row["mode"] == "PAPER_SHADOW" for row in rows)
    Core().run(fixture, tmp_path, {"horizon_ns": 16_000_000_000})
    expected = [json.loads(line) for line in (tmp_path / "fills.jsonl").read_text().splitlines()]
    assert [row["report"] for row in rows] == expected


def test_shadow_rejects_past_availability():
    stream = StringIO('{"type":"FEED_STATUS","time":2,"status":"INVALID"}\n{"time":1}\n')
    with pytest.raises(ValueError, match="Late IPC"):
        shadow(stream, StringIO(), Core())
