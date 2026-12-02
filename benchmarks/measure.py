"""Run both book implementations on identical inputs; publish measured evidence."""
import argparse
import json
import hashlib
import os
from pathlib import Path
import platform
import statistics
import subprocess
from datetime import date


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=Path("build/marketlab_comparison.exe" if os.name == "nt" else "build/marketlab_comparison"))
    parser.add_argument("--count", type=int, default=50000)
    parser.add_argument("--output", type=Path, default=Path("experiments/results"))
    parser.add_argument("--measured-on", default=date.today().isoformat())
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    results = {}
    for name, interval in (("service", 0), ("openloop", 1000)):
        completed = subprocess.run([str(args.binary.resolve()), str(args.count), "42", str(interval)], capture_output=True, check=True, timeout=120)
        report = json.loads(completed.stdout)
        report["measured_on"] = args.measured_on
        report["binary_sha256"] = hashlib.sha256(args.binary.read_bytes()).hexdigest()
        report["environment"] = {"platform": platform.platform(), "processor": os.environ.get("PROCESSOR_IDENTIFIER", platform.processor()),
                                 "logical_processors": os.cpu_count(), "python": platform.python_version(), "warmup_commands": 2000,
                                 "notes": "Unpinned desktop process; fixed storage excludes indexes, output vectors and general allocator overhead."}
        (args.output / f"benchmark-{name}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
        results[name] = report
    lines = ["# Measured book comparison", "", f"Measured on {args.measured_on}; seed 42; three repeats per workload and engine.", "",
             "Environment: " + results["service"]["environment"]["platform"] + "; " + results["service"]["environment"]["processor"] + ".", "",
             "Compiler: " + results["service"]["compiler"] + ". Release build, one writer, 2,000-command warmup in a separate book. Engine order alternates between repeats.", "",
             "| Workload | Engine | Median commands/s | Median p99 service (ns) | Fixed level + pool storage (bytes) |",
             "| --- | --- | ---: | ---: | ---: |"]
    for workload in results["service"]["workloads"]:
        for engine in ("map", "ladder"):
            rows = [row for repeat in workload["repeats"] for row in repeat if row["engine"] == engine]
            lines.append(f'| {workload["name"]} | {engine} | {statistics.median(r["commands_per_second"] for r in rows):,.0f} | {statistics.median(r["service_p99_ns"] for r in rows):,.0f} | {rows[0]["fixed_level_storage_bytes"]:,} |')
    lines += ["", "Raw inputs are seeded and checksummed. Every repeat verifies the complete event-output hash across both engines. These measurements include matching and event-vector operations, and exclude input generation, book construction, event hashing, networking and persistence.", "",
              "The ladder supports integer prices 1 through 20,000, uses a bitmap to skip empty levels, and recycles FIFO nodes from two preallocated 8 MiB arenas. Out-of-range orders throw before mutation; arena exhaustion throws without falling back to the heap. Order indexes, lifecycle history and output vectors still allocate. Map storage is dynamic: zero in the fixed-storage column does not mean zero memory use.", "",
              "Open-loop results use independently scheduled 1,000 ns arrivals (1 million offered commands/s). End-to-end latency includes generator lateness and backlog; all arrivals are processed, including late arrivals. This is a busy-wait, in-process load test, not gateway latency. Raw files include p50/p95/p99/p99.9 service times, p99 arrival-to-completion time, achieved throughput, lateness and output hashes.", "",
              "The desktop process is not CPU-pinned. Timer granularity, scheduling and allocation affect the tails; some service samples are at or below timer resolution. Three repeats describe these runs, not a confidence interval or a production throughput guarantee. Total RSS and cross-platform comparisons have not been measured.", "",
              "Reproduce: `python benchmarks/measure.py --count 50000`. Raw evidence: [service](../experiments/results/benchmark-service.json), [open loop](../experiments/results/benchmark-openloop.json).", ""]
    Path("docs/benchmark_results.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
