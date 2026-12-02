"""Transactional local run registry, immutable outbox and idempotent projections."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import time
import uuid

from .research import Core, canonical, digest, read_events, validate_options, write_json


class Store:
    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / "marketlab.sqlite3"
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS runs (
                  id TEXT PRIMARY KEY, status TEXT NOT NULL, created REAL NOT NULL,
                  options TEXT NOT NULL, input_hash TEXT NOT NULL, error TEXT, report TEXT);
                CREATE TABLE IF NOT EXISTS outbox (
                  event_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, seq INTEGER NOT NULL,
                  envelope TEXT NOT NULL, published INTEGER NOT NULL DEFAULT 0,
                  UNIQUE(run_id, seq));
                CREATE TABLE IF NOT EXISTS projections (
                  consumer TEXT NOT NULL, event_id TEXT NOT NULL, run_id TEXT NOT NULL,
                  seq INTEGER NOT NULL, envelope TEXT NOT NULL,
                  PRIMARY KEY(consumer, event_id));
                CREATE TABLE IF NOT EXISTS checkpoints (
                  consumer TEXT NOT NULL, run_id TEXT NOT NULL, seq INTEGER NOT NULL,
                  PRIMARY KEY(consumer, run_id));
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.database, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        try:
            with db:
                yield db
        finally:
            db.close()

    def folder(self, run_id: str) -> Path:
        if len(run_id) != 32 or any(c not in "0123456789abcdef" for c in run_id):
            raise ValueError("Invalid run ID")
        return self.root / run_id

    def create(self, dataset: Path, options: dict | None = None) -> str:
        options = validate_options(options or {})
        events = read_events(dataset)
        run_id = uuid.uuid4().hex
        folder = self.folder(run_id)
        folder.mkdir()
        data = b"".join(canonical(e) for e in events)
        (folder / "input.jsonl").write_bytes(data)
        write_json(folder / "options.json", options)
        with self.connect() as db:
            db.execute("INSERT INTO runs(id,status,created,options,input_hash) VALUES(?,?,?,?,?)",
                       (run_id, "queued", time.time(), canonical(options).decode(), digest(data)))
        return run_id

    def execute(self, run_id: str, core: Core, checkpoint: Path | None = None, changes: dict | None = None) -> dict:
        folder = self.folder(run_id)
        with self.connect() as db:
            changed = db.execute("UPDATE runs SET status='running',error=NULL WHERE id=? AND status IN ('queued','interrupted','failed')", (run_id,)).rowcount
            if not changed:
                raise ValueError("Run is absent, already running or already completed")
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        try:
            if digest((folder / "input.jsonl").read_bytes()) != row["input_hash"]:
                raise ValueError("Run input checksum mismatch")
            report = core.resume(checkpoint, folder, changes) if checkpoint else core.run(folder / "input.jsonl", folder, json.loads(row["options"]))
            records = []
            for name in ("events.jsonl", "fills.jsonl"):
                for line in (folder / name).read_text(encoding="utf-8").splitlines():
                    records.append((name, json.loads(line)))
            records.extend([("state.json", json.loads((folder / "state.json").read_bytes())), ("report.json", report)])
            with self.connect() as db:
                for seq, (source, payload) in enumerate(records, 1):
                    envelope = {"schema_version": "marketlab.journal.v1", "run_id": run_id,
                                "instrument": report["instrument"]["symbol"], "seq": seq,
                                "source": source, "payload": payload}
                    envelope["event_id"] = digest(canonical(envelope))
                    db.execute("INSERT OR IGNORE INTO outbox(event_id,run_id,seq,envelope) VALUES(?,?,?,?)",
                               (envelope["event_id"], run_id, seq, canonical(envelope).decode()))
                db.execute("UPDATE runs SET status='completed',report=? WHERE id=?", (canonical(report).decode(), run_id))
            return report
        except BaseException as error:
            with self.connect() as db:
                db.execute("UPDATE runs SET status='failed',error=? WHERE id=?", (str(error), run_id))
            raise

    def recover(self) -> int:
        """Call once at process startup with one API worker; abandoned work can be retried."""
        with self.connect() as db:
            return db.execute("UPDATE runs SET status='interrupted',error='Worker stopped before completion' WHERE status='running'").rowcount

    def get(self, run_id: str) -> dict:
        self.folder(run_id)
        with self.connect() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        result = dict(row)
        for key in ("options", "report"):
            result[key] = json.loads(result[key]) if result[key] else None
        return result

    def list(self, limit: int = 100) -> list[dict]:
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT id,status,created,error FROM runs ORDER BY created DESC LIMIT ?", (min(max(limit, 1), 1000),))]

    def journal(self, run_id: str, after: int = 0, limit: int = 1000) -> list[dict]:
        self.folder(run_id)
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT envelope FROM outbox WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?", (run_id, after, min(limit, 10000)))]

    def project(self, consumer: str, envelope: dict, *, crash_before_checkpoint: bool = False) -> bool:
        """Projection and checkpoint commit together, including during duplicate redelivery."""
        with self.connect() as db:
            inserted = db.execute("INSERT OR IGNORE INTO projections VALUES(?,?,?,?,?)",
                                  (consumer, envelope["event_id"], envelope["run_id"], envelope["seq"], canonical(envelope).decode())).rowcount
            if crash_before_checkpoint:
                raise RuntimeError("Injected crash before checkpoint commit")
            db.execute("INSERT INTO checkpoints VALUES(?,?,?) ON CONFLICT(consumer,run_id) DO UPDATE SET seq=MAX(seq,excluded.seq)",
                       (consumer, envelope["run_id"], envelope["seq"]))
            return bool(inserted)

    def metrics(self) -> str:
        with self.connect() as db:
            rows = db.execute("SELECT status,COUNT(*) FROM runs GROUP BY status").fetchall()
            backlog = db.execute("SELECT COUNT(*) FROM outbox WHERE published=0").fetchone()[0]
            projections = db.execute("SELECT COUNT(*) FROM projections").fetchone()[0]
        lines = ['# TYPE marketlab_runs gauge']
        lines.extend(f'marketlab_runs{{status="{row[0]}"}} {row[1]}' for row in rows)
        lines.extend(['# TYPE marketlab_outbox_pending gauge', f'marketlab_outbox_pending {backlog}',
                      '# TYPE marketlab_projected_events gauge', f'marketlab_projected_events {projections}'])
        for run in self.list(20):
            item = self.get(run["id"])
            if item["report"]:
                report = item["report"]
                values = {"net_pnl": report["performance"]["net_pnl"], "inventory": report["performance"]["final_inventory"],
                          "max_drawdown": report["drawdown"]["max_drawdown"],
                          "feed_valid": int(report["session"]["final_feed_status"] == "VALID")}
                lines.extend(f'marketlab_{name}{{run_id="{run["id"]}"}} {value}' for name, value in values.items())
        return "\n".join(lines) + "\n"
