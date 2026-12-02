"""Public Binance Spot capture with ordered persistence and explicit data-loss markers."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import signal
import sys
import time
import urllib.request
import uuid

SCHEMA_VERSION = "marketlab.raw.v1"
DEFAULT_SYMBOL = "BTCUSDT"
DEFAULT_WS_URL = "wss://stream.binance.com:9443/stream"
DEFAULT_REST_URL = "https://api.binance.com/api/v3/depth"
DEFAULT_BUFFER_SIZE = 10000


def get_current_utc_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def fetch_rest_snapshot(symbol: str, limit: int = 1000):
    request = urllib.request.Request(f"{DEFAULT_REST_URL}?symbol={symbol.upper()}&limit={limit}", headers={"User-Agent": "MarketLab/0.2.0"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


class MarketDataCollector:
    def __init__(self, symbol=DEFAULT_SYMBOL, output_file=None, duration_sec=None, max_messages=None,
                 buffer_size=DEFAULT_BUFFER_SIZE, ws_url=DEFAULT_WS_URL):
        if buffer_size <= 0 or (duration_sec is not None and duration_sec <= 0) or (max_messages is not None and max_messages <= 0):
            raise ValueError("Buffer size, duration and message limit must be positive")
        if not symbol.isalnum():
            raise ValueError("Symbol must be alphanumeric")
        self.symbol, self.output_file = symbol.upper(), output_file
        self.duration_sec, self.max_messages, self.buffer_size, self.ws_url = duration_sec, max_messages, buffer_size, ws_url
        self.session_id, self.capture_seq, self.total_written = uuid.uuid4().hex, 0, 0
        self.queue = asyncio.Queue(maxsize=buffer_size)
        self.running, self.out_fp, self.writer_task = False, None, None
        self.start_mono_ns, self.messages_received = 0, 0
        self.emit_lock = asyncio.Lock()

    def make_record(self, record_type, payload, exchange_ts_ms=None, source_seq=None, metadata=None):
        self.capture_seq += 1
        record = {"schema_version": SCHEMA_VERSION, "session_id": self.session_id,
                  "capture_seq": self.capture_seq, "record_type": record_type,
                  "venue": "BINANCE", "symbol": self.symbol,
                  "recv_utc": get_current_utc_iso(), "recv_mono_ns": time.monotonic_ns(),
                  "exchange_ts_ms": exchange_ts_ms, "source_seq": source_seq, "payload": payload}
        if metadata:
            record["metadata"] = metadata
        return record

    def write_record(self, record):
        sink = self.out_fp or sys.stdout
        sink.write(json.dumps(record, separators=(",", ":")) + "\n")
        sink.flush()
        self.total_written += 1

    async def writer_loop(self):
        while True:
            record = await self.queue.get()
            try:
                if record is None:
                    return
                await asyncio.to_thread(self.write_record, record)
            finally:
                self.queue.task_done()

    async def enqueue(self, record):
        put = asyncio.create_task(self.queue.put(record))
        done, _ = await asyncio.wait([put, self.writer_task], return_when=asyncio.FIRST_COMPLETED)
        if self.writer_task in done:
            if record is None and put in done and self.writer_task.exception() is None:
                return
            put.cancel()
            await asyncio.gather(put, return_exceptions=True)
            await self.writer_task  # Propagate disk failures; never hang on a full queue.
            raise RuntimeError("Capture writer stopped unexpectedly")
        await put

    async def emit(self, record_type, payload, *, stream=False, **fields):
        async with self.emit_lock:
            record = self.make_record(record_type, payload, **fields)
            if stream:
                try:
                    self.queue.put_nowait(record)
                    return
                except asyncio.QueueFull:
                    self.running = False
                    record = self.make_record("DATA_LOSS", {"reason": "BUFFER_OVERFLOW", "buffer_capacity": self.buffer_size,
                                                            "dropped_capture_seq": record["capture_seq"]})
            await self.enqueue(record)

    def remaining(self):
        if self.duration_sec is None:
            return 10.0
        return max(.001, self.duration_sec - (time.monotonic_ns() - self.start_mono_ns) / 1e9)

    async def receive(self, socket):
        while self.running:
            if self.duration_sec is not None and self.remaining() <= .001:
                self.running = False
                return
            try:
                message = await asyncio.wait_for(socket.recv(), timeout=min(1, self.remaining()))
            except asyncio.TimeoutError:
                continue
            data = json.loads(message)
            if not isinstance(data, dict):
                raise ValueError("WebSocket message must be an object")
            inner = data.get("data", data)
            await self.emit("STREAM_MESSAGE", data, stream=True, exchange_ts_ms=inner.get("E"),
                            source_seq=inner.get("u", inner.get("t")),
                            metadata={"stream": data.get("stream", ""), "event_type": inner.get("e", "")})
            self.messages_received += 1
            if self.max_messages is not None and self.messages_received >= self.max_messages:
                self.running = False

    async def run(self):
        import websockets
        if self.output_file:
            target = Path(self.output_file)
            target.parent.mkdir(parents=True, exist_ok=True)
            self.out_fp = target.open("w", encoding="utf-8", newline="\n")
        self.running, self.start_mono_ns = True, time.monotonic_ns()
        self.writer_task = asyncio.create_task(self.writer_loop())
        delay = 1.0
        url = f"{self.ws_url}?streams={self.symbol.lower()}@depth@100ms/{self.symbol.lower()}@trade"
        try:
            await self.emit("SESSION_START", {"ws_url": self.ws_url, "duration_sec": self.duration_sec,
                                               "max_messages": self.max_messages, "buffer_size": self.buffer_size})
            while self.running:
                if self.duration_sec is not None and self.remaining() <= .001:
                    break
                reader = None
                try:
                    await self.emit("CONNECTION_EVENT", {"action": "CONNECTING", "url": url})
                    async with websockets.connect(url, ping_interval=20, ping_timeout=10, open_timeout=min(10, self.remaining()), max_queue=16) as socket:
                        await self.emit("CONNECTION_EVENT", {"action": "CONNECTED"})
                        # Receive and timestamp deltas while the REST request is in flight.
                        reader = asyncio.create_task(self.receive(socket))
                        try:
                            snapshot = await asyncio.wait_for(asyncio.to_thread(fetch_rest_snapshot, self.symbol), timeout=min(10, self.remaining()))
                            await self.emit("SNAPSHOT", snapshot, source_seq=snapshot.get("lastUpdateId"))
                        except Exception as error:
                            await self.emit("DATA_LOSS", {"reason": "SNAPSHOT_FAILED", "error": str(error)})
                        await reader
                        delay = 1.0
                except Exception as error:
                    if self.writer_task.done():
                        await self.writer_task
                    await self.emit("CONNECTION_EVENT", {"action": "DISCONNECTED", "error": str(error)})
                    if self.running:
                        await asyncio.sleep(min(delay, self.remaining()))
                        delay = min(30, delay * 2)
                finally:
                    if reader is not None and not reader.done():
                        reader.cancel()
                        await asyncio.gather(reader, return_exceptions=True)
        finally:
            self.running = False
            try:
                if self.writer_task.done():
                    await self.writer_task
                await self.emit("SESSION_END", {"stream_messages": self.messages_received,
                                                "elapsed_sec": (time.monotonic_ns() - self.start_mono_ns) / 1e9})
                await self.enqueue(None)
                await self.writer_task
            finally:
                if self.out_fp:
                    self.out_fp.close()
                    self.out_fp = None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL)
    parser.add_argument("--output", "-o")
    parser.add_argument("--duration", "-d", type=float)
    parser.add_argument("--limit", "-n", type=int)
    parser.add_argument("--buffer-size", type=int, default=DEFAULT_BUFFER_SIZE)
    args = parser.parse_args()
    collector = MarketDataCollector(args.symbol, args.output, args.duration, args.limit, args.buffer_size)
    def stop(signum, frame):
        collector.running = False
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    asyncio.run(collector.run())


if __name__ == "__main__":
    main()
