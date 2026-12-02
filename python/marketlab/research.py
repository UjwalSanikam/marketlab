"""Deterministic experiments and a narrow, process-isolated C++ boundary."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
from typing import Any


def canonical(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Atomic replacement: a crash leaves either the previous complete file or the new one.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(canonical(value))
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


NUMERIC_OPTIONS = {
    "quote_size", "half_spread", "skew", "rebalance_threshold", "queue_pct",
    "slippage_ticks", "impact_ticks", "maker_fee", "taker_fee", "starting_cash",
    "starting_inv", "md_delay_ns", "strategy_delay_ns", "oe_delay_ns", "er_delay_ns",
    "horizon_ns", "max_data_age_ns", "max_inventory", "max_order_qty",
    "max_order_notional", "max_drawdown", "branch_at_ns", "branch_oe_delay_ns",
    "branch_max_inventory",
}
ENUM_OPTIONS = {
    "strategy_mode": {"MARKET_MAKER", "TAKER", "HYBRID"},
    "queue_model": {"CONSERVATIVE", "OPTIMISTIC", "PROPORTIONAL"},
    "impact_model": {"NONE", "FIXED_SLIPPAGE", "LINEAR_IMPACT"},
}


def validate_options(options: dict) -> dict:
    if not isinstance(options, dict):
        raise ValueError("Options must be an object")
    for key, value in options.items():
        if key in NUMERIC_OPTIONS:
            if type(value) is not int or not 0 <= value <= (2**63 - 1):
                raise ValueError(f"{key} must be a nonnegative signed 64-bit integer")
            if key in {"max_order_qty", "max_order_notional"} and value == 0:
                raise ValueError(f"{key} must be positive")
            if key in {"maker_fee", "taker_fee"} and value > 10000:
                raise ValueError("fee must be <= 10000 bps")
            if key == "queue_pct" and value > 100:
                raise ValueError("queue_pct must be <= 100")
        elif key in ENUM_OPTIONS:
            if not isinstance(value, str) or value not in ENUM_OPTIONS[key]:
                raise ValueError(f"Invalid {key}")
        else:
            raise ValueError(f"Unknown option: {key}")
    return dict(options)


def read_events(path: Path) -> list[dict]:
    events = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        event = json.loads(line)
        if not isinstance(event, dict) or type(event.get("time")) is not int or not 0 <= event["time"] < 2**64:
            raise ValueError(f"Invalid receipt time on line {number}")
        if event.get("type") not in {"SNAPSHOT", "DEPTH_UPDATE", "PUBLIC_TRADE", "FEED_STATUS"}:
            raise ValueError(f"Invalid event type on line {number}")
        events.append(event)
    if not events:
        raise ValueError("Dataset is empty")
    return sorted(events, key=lambda e: e["time"])


class Core:
    def __init__(self, executable: Path | str | None = None):
        root = Path(__file__).resolve().parents[2]
        self.executable = Path(executable or os.environ.get("MARKETLAB_BIN", root / "build" / ("marketlab.exe" if os.name == "nt" else "marketlab"))).resolve()
        if not self.executable.is_file():
            raise FileNotFoundError(f"Build the C++ CLI first: {self.executable}")

    def run(self, dataset: Path, output: Path, options: dict | None = None) -> dict:
        options = validate_options(options or {})
        read_events(dataset)
        output.mkdir(parents=True, exist_ok=True)
        names = {"events": "jsonl", "fills": "jsonl", "state": "json", "report": "json", "manifest": "json"}
        command = [str(self.executable), "backtest", "--input", str(dataset.resolve()), "--verify"]
        for key, value in sorted(options.items()):
            command.extend(["--" + key.replace("_", "-"), str(value)])
        for name, suffix in names.items():
            command.extend([f"--{name}-out", str((output / f"{name}.{suffix}").resolve())])
        completed = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
        (output / "runtime.log").write_text(completed.stdout + completed.stderr, encoding="utf-8")
        if completed.returncode:
            raise RuntimeError(completed.stderr.strip() or f"Core exited {completed.returncode}")
        report = json.loads((output / "report.json").read_bytes())
        if not report["conservation"]["cash_conserved"] or not report["conservation"]["inventory_conserved"]:
            raise RuntimeError("Core conservation audit failed")
        provenance = {"schema": "marketlab.run.v1", "input_sha256": digest(dataset.read_bytes()),
                      "binary_sha256": digest(self.executable.read_bytes()), "options": options,
                      "artifacts": {f"{n}.{s}": digest((output / f"{n}.{s}").read_bytes()) for n, s in names.items()}}
        write_json(output / "provenance.json", provenance)
        return report

    def checkpoint(self, dataset: Path, checkpoint: Path, boundary_ns: int, options: dict | None = None) -> dict:
        if type(boundary_ns) is not int or boundary_ns <= 0:
            raise ValueError("Checkpoint boundary must be positive")
        events = read_events(dataset)
        if not events[0]["time"] <= boundary_ns <= events[-1]["time"]:
            raise ValueError("Checkpoint must be within the dataset")
        options = validate_options(options or {})
        if any(key.startswith("branch_") or key == "horizon_ns" for key in options):
            raise ValueError("Checkpoints require an uninterrupted baseline configuration")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            self.run(dataset, output, {**options, "horizon_ns": boundary_ns})
            hashes = {name: digest((output / name).read_bytes()) for name in ["events.jsonl", "fills.jsonl", "state.json", "report.json"]}
            snapshot = json.loads((output / "state.json").read_bytes())
        result = {"schema": "marketlab.checkpoint.v1", "recovery": "deterministic-prefix-replay",
                  "boundary_ns": boundary_ns, "events": events, "options": options,
                  "snapshot": snapshot, "input_sha256": digest(dataset.read_bytes()),
                  "binary_sha256": digest(self.executable.read_bytes()), "prefix_hashes": hashes}
        result["checksum"] = digest(canonical(result))
        write_json(checkpoint, result)
        return result

    def resume(self, checkpoint: Path, output: Path, changes: dict | None = None) -> dict:
        saved = json.loads(checkpoint.read_bytes())
        checksum = saved.pop("checksum")
        if saved.get("schema") != "marketlab.checkpoint.v1" or digest(canonical(saved)) != checksum:
            raise ValueError("Checkpoint checksum/schema mismatch")
        if digest(self.executable.read_bytes()) != saved["binary_sha256"]:
            raise ValueError("Checkpoint requires the identical core binary")
        changes = changes or {}
        if set(changes) - {"oe_delay_ns", "max_inventory"}:
            raise ValueError("Branches support oe_delay_ns and max_inventory changes")
        validate_options(changes)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            dataset = folder / "input.jsonl"
            dataset.write_bytes(b"".join(canonical(e) for e in saved["events"]))
            prefix = folder / "prefix"
            self.run(dataset, prefix, {**saved["options"], "horizon_ns": saved["boundary_ns"]})
            if any(digest((prefix / n).read_bytes()) != h for n, h in saved["prefix_hashes"].items()):
                raise ValueError("Checkpoint prefix state did not reproduce")
            branch = {"branch_at_ns": saved["boundary_ns"] + 1} if changes else {}
            branch.update({"branch_" + k: v for k, v in changes.items()})
            return self.run(dataset, output, {**saved["options"], **branch})


def inject_faults(events: list[dict], *, seed: int = 42, drop_every: int = 0,
                  duplicate_every: int = 0, delay_ns: int = 0, jitter_ns: int = 0,
                  partition_start_ns: int = 0, partition_end_ns: int = 0) -> tuple[list[dict], list[dict]]:
    """Fault only receipt availability; preserve source IDs and record every decision."""
    if any(type(v) is not int or v < 0 for v in [seed, drop_every, duplicate_every, delay_ns, jitter_ns, partition_start_ns, partition_end_ns]):
        raise ValueError("Fault parameters must be nonnegative integers")
    if partition_end_ns and partition_end_ns <= partition_start_ns:
        raise ValueError("Partition end must follow start")
    rng = random.Random(seed)
    result, audit = [], []
    for index, original in enumerate(events, 1):
        event = dict(original)
        stream = event["type"] in {"DEPTH_UPDATE", "PUBLIC_TRADE"}
        dropped = stream and ((drop_every and index % drop_every == 0) or
                              partition_start_ns <= event["time"] < partition_end_ns)
        if dropped:
            audit.append({"source_index": index, "source_time": event["time"], "action": "DROP"})
            if event["type"] == "DEPTH_UPDATE":
                result.append({"type": "FEED_STATUS", "time": event["time"], "status": "INVALID", "reason": f"FAULT_DROP:{index}"})
            continue
        if stream:
            event["time"] += delay_ns + (rng.randrange(jitter_ns + 1) if jitter_ns else 0)
            if event["time"] >= 2**64:
                raise ValueError("Fault receipt time overflow")
        result.append(event)
        if event["time"] != original["time"]:
            audit.append({"source_index": index, "source_time": original["time"], "available_time": event["time"], "action": "DELAY"})
        if stream and duplicate_every and index % duplicate_every == 0:
            result.append(dict(event))
            audit.append({"source_index": index, "source_time": original["time"], "action": "DUPLICATE"})
    return sorted(result, key=lambda e: e["time"]), audit


def compare_reports(baseline: dict, branch: dict) -> dict:
    result = {}
    for section in ["performance", "orders_and_fills", "inventory_profile", "drawdown"]:
        result[section] = {key: {"baseline": value, "branch": branch[section][key], "delta": branch[section][key] - value}
                           for key, value in baseline[section].items()
                           if type(value) in (int, float) and type(branch[section].get(key)) in (int, float)}
    return result
