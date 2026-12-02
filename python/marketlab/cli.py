"""Command-line research workflows; all outputs are portable local artifacts."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

from .analytics import features
from .research import Core, canonical, compare_reports, digest, inject_faults, read_events, write_json
from .store import Store


def demo(core: Core, dataset: Path, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    baseline = core.run(dataset, output / "baseline")
    repeated = core.run(dataset, output / "repeated")
    names = ["events.jsonl", "fills.jsonl", "state.json", "report.json", "manifest.json"]
    reproducible = all((output / "baseline" / n).read_bytes() == (output / "repeated" / n).read_bytes() for n in names)
    events = read_events(dataset)
    boundary = events[0]["time"] + (events[-1]["time"] - events[0]["time"]) // 2
    checkpoint = output / "checkpoint.json"
    core.checkpoint(dataset, checkpoint, boundary)
    recovered = core.resume(checkpoint, output / "recovered")
    recovery_matches = all((output / "baseline" / n).read_bytes() == (output / "recovered" / n).read_bytes() for n in ["events.jsonl", "fills.jsonl", "state.json", "report.json"])
    branch = core.resume(checkpoint, output / "branch", {"oe_delay_ns": 50_000_000})
    fault_events, audit = inject_faults(events, drop_every=2, seed=42)
    fault_path = output / "fault_input.jsonl"
    fault_path.write_bytes(b"".join(canonical(e) for e in fault_events))
    fault = core.run(fault_path, output / "fault")
    write_json(output / "fault_audit.json", audit)
    latency = {}
    for milliseconds in (1, 10, 50):
        latency[str(milliseconds)] = core.run(dataset, output / f"latency_{milliseconds}ms", {"oe_delay_ns": milliseconds * 1_000_000})
    queues = {model: core.run(dataset, output / model.lower(), {"queue_model": model})
              for model in ("CONSERVATIVE", "PROPORTIONAL", "OPTIMISTIC")}
    store = Store(output / "registry")
    run_id = store.create(dataset)
    store.execute(run_id, core)
    journal = store.journal(run_id, limit=10000)
    for envelope in journal:
        store.project("demo", envelope)
        store.project("demo", envelope)
    with store.connect() as db:
        projection_count = db.execute("SELECT COUNT(*) FROM projections WHERE consumer='demo' AND run_id=?", (run_id,)).fetchone()[0]
    result = {"schema": "marketlab.demo.v1", "reproducible": reproducible, "recovery_matches": recovery_matches,
              "idempotent_projection": projection_count == len(journal), "checkpoint_boundary_ns": boundary,
              "branch_comparison": compare_reports(baseline, branch), "fault_comparison": compare_reports(baseline, fault),
              "fault_actions": len(audit), "latency_comparisons": {ms: compare_reports(baseline, report) for ms, report in latency.items()},
              "queue_comparisons": {model: compare_reports(baseline, report) for model, report in queues.items()}}
    write_json(output / "demo_report.json", result)
    write_json(output / "features.json", features(events))
    if not all(result[k] for k in ("reproducible", "recovery_matches", "idempotent_projection")):
        raise RuntimeError("Demonstration correctness gate failed")
    return result


def main():
    parser = argparse.ArgumentParser(description="MarketLab research and operations")
    parser.add_argument("--binary", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "demo", "fault", "checkpoint", "features", "sweep"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--input", type=Path, default=Path("data/fixtures/calibration_fixture_norm.jsonl"))
        cmd.add_argument("--output", type=Path, required=True)
        if name in ("run", "checkpoint"):
            cmd.add_argument("--options", default="{}", help="JSON object of core options")
        if name == "checkpoint":
            cmd.add_argument("--boundary-ns", type=int, required=True)
        if name == "fault":
            for flag, default in (("seed", 42), ("drop-every", 0), ("duplicate-every", 0), ("delay-ns", 0), ("jitter-ns", 0), ("partition-start-ns", 0), ("partition-end-ns", 0)):
                cmd.add_argument("--" + flag, type=int, default=default)
        if name == "features":
            cmd.add_argument("--parquet", action="store_true")
        if name == "sweep":
            cmd.add_argument("--grid", type=Path, required=True, help="JSON list of option objects")
            cmd.add_argument("--workers", type=int, default=2)
    resume = commands.add_parser("resume")
    resume.add_argument("--checkpoint", type=Path, required=True)
    resume.add_argument("--output", type=Path, required=True)
    resume.add_argument("--changes", default="{}")
    args = parser.parse_args()
    if args.command == "features":
        rows = features(read_events(args.input))
        if args.parquet:
            import pyarrow as pa
            import pyarrow.parquet as pq
            args.output.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(pa.Table.from_pylist(rows), args.output)
        else:
            write_json(args.output, rows)
    elif args.command == "fault":
        options = {k: getattr(args, k) for k in ("seed", "drop_every", "duplicate_every", "delay_ns", "jitter_ns", "partition_start_ns", "partition_end_ns")}
        events, audit = inject_faults(read_events(args.input), **options)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(b"".join(canonical(e) for e in events))
        write_json(args.output.with_suffix(".audit.json"), {"options": options, "input_sha256": digest(args.input.read_bytes()), "actions": audit})
    else:
        core = Core(args.binary)
        if args.command == "run":
            report = core.run(args.input, args.output, json.loads(args.options))
            print(json.dumps(report["performance"], indent=2))
        elif args.command == "demo":
            report = demo(core, args.input, args.output)
            print(json.dumps({k: report[k] for k in ("reproducible", "recovery_matches", "idempotent_projection")}, indent=2))
        elif args.command == "checkpoint":
            core.checkpoint(args.input, args.output, args.boundary_ns, json.loads(args.options))
        elif args.command == "resume":
            core.resume(args.checkpoint, args.output, json.loads(args.changes))
        elif args.command == "sweep":
            grid = json.loads(args.grid.read_bytes())
            if not isinstance(grid, list) or not grid or not 1 <= args.workers <= 16:
                raise ValueError("Provide a nonempty option grid and 1-16 workers")
            def run(item):
                index, options = item
                return {"index": index, "options": options, "report": core.run(args.input, args.output / str(index), options)}
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                rows = list(pool.map(run, enumerate(grid)))
            write_json(args.output / "sweep.json", rows)


if __name__ == "__main__":
    main()
