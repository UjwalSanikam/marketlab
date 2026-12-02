from pathlib import Path

from fastapi.testclient import TestClient

from marketlab.api import create_app
from marketlab.research import Core


def test_api_runs_artifacts_websocket_and_metrics(tmp_path):
    datasets = Path(__file__).resolve().parents[2] / "data/fixtures"
    app = create_app(tmp_path, datasets, Core())
    with TestClient(app) as client:
        assert client.get("/health").json()["core_available"]
        assert "calibration_fixture_norm.jsonl" in client.get("/datasets").json()
        response = client.post("/runs", json={})
        assert response.status_code == 202
        run_id = response.json()["id"]
        run = client.get(f"/runs/{run_id}").json()
        assert run["status"] == "completed"
        assert client.get(f"/runs/{run_id}/artifacts/report.json").status_code == 200
        assert client.get(f"/runs/{run_id}/artifacts/input.jsonl").status_code == 404
        journal = client.get(f"/runs/{run_id}/journal").json()
        assert journal and journal[-1]["source"] == "report.json"
        with client.websocket_connect(f"/runs/{run_id}/stream?after={journal[-1]['seq'] - 1}") as socket:
            assert socket.receive_json() == journal[-1]
            assert socket.receive_json()["status"] == "completed"
        assert "marketlab_net_pnl" in client.get("/metrics").text
        assert client.post(f"/runs/{run_id}/retry").status_code == 409
        assert client.post(f"/runs/{run_id}/checkpoint", json={"boundary_ns": 8_000_000_000}).status_code == 200
        branch = client.post(f"/runs/{run_id}/branches", json={"changes": {"oe_delay_ns": 50_000_000}})
        assert branch.status_code == 202
        assert client.get(f"/runs/{branch.json()['id']}").json()["status"] == "completed"
        assert client.post(f"/runs/{run_id}/branches", json={"changes": {"starting_cash": 1}}).status_code == 400
        assert client.get("/runs/bad").status_code == 404


def test_api_rejects_traversal_and_unknown_options(tmp_path):
    datasets = Path(__file__).resolve().parents[2] / "data/fixtures"
    with TestClient(create_app(tmp_path, datasets, Core())) as client:
        assert client.post("/runs", json={"dataset": "../demo_session.json"}).status_code == 400
        assert client.post("/runs", json={"options": {"shell": "whoami"}}).status_code == 400
        assert client.post("/runs", json={"options": {"starting_cash": -1}}).status_code == 400
        assert client.post("/runs", json={"options": {"strategy_mode": []}}).status_code == 400


def test_health_reports_missing_core_as_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKETLAB_BIN", str(tmp_path / "missing-core.exe"))
    with TestClient(create_app(tmp_path)) as client:
        assert client.get("/health").status_code == 503
