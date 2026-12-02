"""Read-only market features and historical risk; never runs on order admission."""
from __future__ import annotations

from collections import deque
import math
import statistics


def historical_risk(returns: list[float], confidence: float = .95, minimum: int = 20) -> dict:
    if not 0 < confidence < 1 or minimum < 2:
        raise ValueError("Invalid confidence or history requirement")
    if len(returns) < minimum:
        return {"status": "INSUFFICIENT_HISTORY", "samples": len(returns), "var": None, "expected_shortfall": None}
    losses = sorted(-value for value in returns)
    index = max(0, math.ceil(confidence * len(losses)) - 1)
    tail = losses[index:]
    return {"status": "VALID", "samples": len(returns), "confidence": confidence,
            "var": max(0, losses[index]), "expected_shortfall": max(0, statistics.mean(tail))}


def features(events: list[dict], window_ns: int = 5_000_000_000, depth: int = 5) -> list[dict]:
    if window_ns <= 0 or depth <= 0:
        raise ValueError("Window and depth must be positive")
    bids, asks = {}, {}
    trades, marks = deque(), deque()
    last_id, valid, synchronizing = 0, False, False
    result = []
    for event in sorted(events, key=lambda e: e["time"]):
        time = event["time"]
        kind = event["type"]
        if kind == "SNAPSHOT":
            bids = {p: q for p, q in event["bids"] if q > 0}
            asks = {p: q for p, q in event["asks"] if q > 0}
            last_id = event["last_update_id"]
            valid = bool(event.get("synchronized", False))
            synchronizing = not valid
        elif kind == "DEPTH_UPDATE" and (valid or synchronizing) and event["u"] > last_id:
            if event["U"] > last_id + 1:
                valid, synchronizing = False, False
            else:
                for book, side in ((bids, "bids"), (asks, "asks")):
                    for price, quantity in event[side]:
                        if quantity > 0:
                            book[price] = quantity
                        else:
                            book.pop(price, None)
                last_id, valid, synchronizing = event["u"], True, False
        elif kind == "FEED_STATUS" and event["status"] != "VALID":
            valid, synchronizing = False, False
        elif kind == "PUBLIC_TRADE" and valid:
            trades.append((time, event["price"], event["qty"]))
        bid, ask = max(bids, default=None), min(asks, default=None)
        if bid is not None and ask is not None and bid >= ask:
            valid, synchronizing = False, False
        mid = (bid + ask) / 2 if valid and bid is not None and ask is not None else None
        if mid is not None:
            marks.append((time, mid))
        while trades and trades[0][0] < time - window_ns:
            trades.popleft()
        while marks and marks[0][0] < time - window_ns:
            marks.popleft()
        returns = [math.log(b[1] / a[1]) for a, b in zip(marks, list(marks)[1:])]
        bdepth = sum(bids[p] for p in sorted(bids, reverse=True)[:depth]) if valid else 0
        adepth = sum(asks[p] for p in sorted(asks)[:depth]) if valid else 0
        volume = sum(q for _, _, q in trades)
        result.append({"time": time, "valid": valid, "mid": mid,
                       "spread": ask - bid if mid is not None else None,
                       "bid_depth": bdepth if valid else None, "ask_depth": adepth if valid else None,
                       "imbalance": (bdepth - adepth) / (bdepth + adepth) if valid and bdepth + adepth else None,
                       "vwap": sum(p * q for _, p, q in trades) / volume if valid and volume else None,
                       "realized_volatility": statistics.pstdev(returns) if valid and len(returns) >= 2 else None,
                       "risk": historical_risk(returns) if valid else {"status": "STALE", "var": None, "expected_shortfall": None}})
    return result
