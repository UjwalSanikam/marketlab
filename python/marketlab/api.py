"""Local research control plane. Start with a single Uvicorn worker."""
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from .research import Core, validate_options
from .store import Store


class RunRequest(BaseModel):
    dataset: str = "calibration_fixture_norm.jsonl"
    options: dict = Field(default_factory=dict)


class CheckpointRequest(BaseModel):
    boundary_ns: int = Field(gt=0)


class BranchRequest(BaseModel):
    changes: dict = Field(default_factory=dict)


def create_app(root: Path | None = None, datasets: Path | None = None, core: Core | None = None) -> FastAPI:
    store = Store(root or Path(os.environ.get("MARKETLAB_RUNS", "runs")))
    dataset_root = (datasets or Path(os.environ.get("MARKETLAB_DATASETS", "data/fixtures"))).resolve()

    @asynccontextmanager
    async def lifespan(app):
        store.recover()
        yield

    app = FastAPI(title="MarketLab", version="0.2.0", lifespan=lifespan)
    app.state.store = store

    def get_core():
        return core or Core()

    def get_run(run_id):
        try:
            return store.get(run_id)
        except (ValueError, KeyError):
            raise HTTPException(404, "Run not found")

    @app.get("/health")
    def health():
        try:
            available = get_core().executable.is_file()
        except OSError:
            available = False
        if not available:
            raise HTTPException(503, "Core executable unavailable; build or configure MARKETLAB_BIN")
        return {"status": "ok", "core_available": True, "mode": "paper-research"}

    @app.get("/datasets")
    def list_datasets():
        return sorted(p.name for p in dataset_root.glob("*_norm.jsonl"))

    @app.get("/runs")
    def list_runs():
        return store.list()

    @app.post("/runs", status_code=202)
    def create_run(request: RunRequest, tasks: BackgroundTasks):
        dataset = (dataset_root / request.dataset).resolve()
        if dataset.parent != dataset_root or not dataset.is_file() or dataset.suffix != ".jsonl":
            raise HTTPException(400, "Choose a dataset from /datasets")
        try:
            options = validate_options(request.options)
            engine = get_core()
            run_id = store.create(dataset, options)
        except (ValueError, OSError) as error:
            raise HTTPException(400, str(error))
        tasks.add_task(execute, run_id, engine)
        return {"id": run_id, "status": "queued"}

    def execute(run_id, engine, checkpoint=None, changes=None):
        try:
            store.execute(run_id, engine, checkpoint, changes)
        except Exception:
            pass  # Error and failed status are persisted for GET /runs/{id}.

    @app.get("/runs/{run_id}")
    def run(run_id: str):
        return get_run(run_id)

    @app.post("/runs/{run_id}/checkpoint")
    def checkpoint(run_id: str, request: CheckpointRequest):
        item = get_run(run_id)
        if item["status"] != "completed":
            raise HTTPException(409, "Checkpoint requires a completed baseline run")
        folder = store.folder(run_id)
        try:
            saved = get_core().checkpoint(folder / "input.jsonl", folder / "checkpoint.json", request.boundary_ns, item["options"])
        except (ValueError, RuntimeError) as error:
            raise HTTPException(400, str(error))
        return {"boundary_ns": saved["boundary_ns"], "checksum": saved["checksum"], "recovery": saved["recovery"]}

    @app.post("/runs/{run_id}/branches", status_code=202)
    def branch(run_id: str, request: BranchRequest, tasks: BackgroundTasks):
        item = get_run(run_id)
        checkpoint_path = store.folder(run_id) / "checkpoint.json"
        if item["status"] != "completed" or not checkpoint_path.is_file():
            raise HTTPException(409, "Create a baseline checkpoint first")
        try:
            validate_options(request.changes)
            if set(request.changes) - {"oe_delay_ns", "max_inventory"}:
                raise ValueError("Branch changes support oe_delay_ns and max_inventory")
            checkpoint_data = checkpoint_path.read_bytes()
            saved = json.loads(checkpoint_data)
            options = {**item["options"]}
            if request.changes:
                options["branch_at_ns"] = saved["boundary_ns"] + 1
                options.update({"branch_" + k: v for k, v in request.changes.items()})
            new_id = store.create(store.folder(run_id) / "input.jsonl", options)
            # Copy the checkpoint so concurrent checkpoint replacement cannot alter this branch.
            branch_checkpoint = store.folder(new_id) / "recovery.json"
            branch_checkpoint.write_bytes(checkpoint_data)
        except ValueError as error:
            raise HTTPException(400, str(error))
        tasks.add_task(execute, new_id, get_core(), branch_checkpoint, request.changes)
        return {"id": new_id, "parent_id": run_id, "status": "queued"}

    @app.post("/runs/{run_id}/retry", status_code=202)
    def retry(run_id: str, tasks: BackgroundTasks):
        item = get_run(run_id)
        if item["status"] not in {"interrupted", "failed", "queued"}:
            raise HTTPException(409, "Only failed, interrupted or queued runs can be retried")
        tasks.add_task(execute, run_id, get_core())
        return {"id": run_id, "status": "queued"}

    @app.get("/runs/{run_id}/journal")
    def journal(run_id: str, after: int = 0):
        get_run(run_id)
        return store.journal(run_id, max(0, after))

    @app.get("/runs/{run_id}/artifacts/{name}")
    def artifact(run_id: str, name: str):
        item = get_run(run_id)
        allowed = {"events.jsonl", "fills.jsonl", "state.json", "report.json", "manifest.json", "provenance.json", "runtime.log", "checkpoint.json"}
        if item["status"] != "completed" or name not in allowed or not (store.folder(run_id) / name).is_file():
            raise HTTPException(404, "Artifact not available")
        return FileResponse(store.folder(run_id) / name)

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics():
        return store.metrics()

    @app.websocket("/runs/{run_id}/stream")
    async def stream(socket: WebSocket, run_id: str, after: int = 0):
        import asyncio
        try:
            get_run(run_id)
        except HTTPException:
            await socket.close(code=1008)
            return
        await socket.accept()
        try:
            while True:
                events = store.journal(run_id, after)
                for envelope in events:
                    await socket.send_json(envelope)
                    after = envelope["seq"]
                item = get_run(run_id)
                if not events and item["status"] in {"completed", "failed", "interrupted"}:
                    await socket.send_json({"status": item["status"], "after": after})
                    await socket.close()
                    return
                await asyncio.sleep(.1)
        except WebSocketDisconnect:
            return

    return app


app = create_app()
