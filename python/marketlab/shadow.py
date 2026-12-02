"""Conservative paper execution over a normalized JSONL IPC stream.

Uses deterministic prefix reconstruction rather than a second accounting engine.
Only completed receipt-time groups are admitted; an older timestamp is rejected.
This reference implementation prioritizes parity over throughput (O(n^2) replay).
"""
import argparse
import json
from pathlib import Path
import sys
import tempfile

from .research import Core, canonical


def shadow(stream, output, core: Core, options: dict | None = None):
    events, emitted = [], []
    watermark = None
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        def flush(time):
            dataset = folder / "input.jsonl"
            dataset.write_bytes(b"".join(canonical(e) for e in events))
            core.run(dataset, folder / "run", {**(options or {}), "horizon_ns": time})
            reports = (folder / "run/fills.jsonl").read_text(encoding="utf-8").splitlines()
            if reports[:len(emitted)] != emitted:
                raise RuntimeError("Paper execution prefix changed; stop shadow session")
            for line in reports[len(emitted):]:
                output.write(json.dumps({"mode": "PAPER_SHADOW", "report": json.loads(line)}) + "\n")
            output.flush()
            emitted[:] = reports
        for line in stream:
            if not line.strip():
                continue
            event = json.loads(line)
            time = event.get("time")
            if type(time) is not int or time <= 0:
                raise ValueError("Shadow requires positive integer receipt times")
            if watermark is not None and time < watermark:
                raise ValueError("Late IPC input would rewrite information availability")
            if watermark is not None and time > watermark:
                # No more inputs at the previous timestamp; safe to admit its scheduled events.
                flush(watermark)
            events.append(event)
            watermark = time
        if events:
            flush(watermark)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Normalized JSONL (default: stdin pipe)")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--options", default="{}")
    args = parser.parse_args()
    if args.input:
        with args.input.open(encoding="utf-8") as stream:
            shadow(stream, sys.stdout, Core(args.binary), json.loads(args.options))
    else:
        shadow(sys.stdin, sys.stdout, Core(args.binary), json.loads(args.options))


if __name__ == "__main__":
    main()
