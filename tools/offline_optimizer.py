"""Independent research-only replay of CashReaper's exported BR trade stream.

This is deliberately not an ATAS execution emulator. Results must be reconciled
against ATAS fills before a parameter set can be called validated.
"""

from __future__ import annotations

import csv
import glob
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.signal import lfilter


INSTANCE = "CashReaper[BR Futures; 73424556]"
_SESSION_ENDS = None
DATA = Path("/opt/clients/petrryzhkov-1786016000/data/files/artifacts/task/41")
BARS = DATA / "CashReaperBars-full-v1-522109477-522755505.csv"
STATS = DATA / "CashReaperStats-imbalance-v1-1884155307-1886267735.csv"


@dataclass(frozen=True)
class Candidate:
    bar: int
    direction: int
    entry_idx: int
    entry_price: int
    delta_pct: float
    abs_delta: int
    recovery: float | None
    imbalance: float | None
    edge_zero: bool
    stop_candle: int
    date: str


def load():
    bars = {}
    with BARS.open(newline="") as f:
        for r in csv.DictReader(f):
            if r["instance"] != INSTANCE:
                continue
            b = int(r["bar"])
            bars[b] = {
                "open": round(float(r["open"]) * 100),
                "high": round(float(r["high"]) * 100),
                "low": round(float(r["low"]) * 100),
                "close": round(float(r["close"]) * 100),
                "volume": int(float(r["volume"])),
                "delta": int(float(r["delta"])),
                "time": r["bar_last_time"],
            }
    ticks = []
    for path in glob.glob(str(DATA / "CashReaperMarketEvents-part0001-v1-*.csv")):
        with open(path, newline="") as f:
            rows = csv.DictReader(f)
            for r in rows:
                if r["instance"] != INSTANCE:
                    continue
                seq = int(r["sequence"])
                if seq > 395264 or r["kind"] != "trade":
                    continue
                ticks.append((seq, int(r["chart_bar"]), round(float(r["price"]) * 100),
                              int(float(r["volume"])), r["direction"], r["time"]))
    ticks.sort()
    assert len(ticks) == 395264 and [t[0] for t in ticks] == list(range(1, 395265))
    prices = np.array([t[2] for t in ticks], dtype=np.int16)
    tick_bar = np.array([t[1] for t in ticks], dtype=np.int16)
    first = {}
    for i, t in enumerate(ticks):
        first.setdefault(t[1], i)
    return bars, ticks, prices, tick_bar, first


def macd(bars, fast=64, slow=144, signal=36):
    closes = np.array([bars[i]["close"] for i in range(max(bars) + 1)], float)
    def ema(x, period, initial):
        k = 2 / (period + 1)
        return lfilter([k], [1, -(1 - k)], x, zi=[(1 - k) * initial])[0]
    line = ema(closes, fast, closes[0]) - ema(closes, slow, closes[0])
    return line - ema(line, signal, 0.0)


def make_candidates(bars, ticks, first):
    footprints = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    delta_paths = {}
    tick_sums = defaultdict(lambda: [0, 0])
    for _, bar, price, vol, direction, _ in ticks:
        if bar not in bars:
            continue
        if direction == "Buy":
            footprints[bar][price][1] += vol
            dv = vol
        elif direction == "Sell":
            footprints[bar][price][0] += vol
            dv = -vol
        else:
            dv = 0
        state = delta_paths.setdefault(bar, [0, 0, 0, False])
        state[0] += dv
        state[1] = min(state[1], state[0])
        state[2] = max(state[2], state[0])
        state[3] |= direction not in ("Buy", "Sell")
        tick_sums[bar][0] += vol
        tick_sums[bar][1] += dv
    result = []
    diagnostics = defaultdict(int)
    for bar in range(2830, max(bars)):
        if bar not in first or bar + 1 not in first or bar - 1 not in bars:
            continue
        c, p = bars[bar], bars[bar - 1]
        d = 1 if c["close"] > c["open"] and p["close"] < p["open"] else -1 if c["close"] < c["open"] and p["close"] > p["open"] else 0
        if not d or max(c["open"], c["close"]) < max(p["open"], p["close"]) or min(c["open"], c["close"]) > min(p["open"], p["close"]):
            continue
        diagnostics["engulfings"] += 1
        fp = footprints[bar]
        edge = fp.get(c["high"] if d == 1 else c["low"], [0, 0])
        edge_zero = edge[0] == 0 and edge[1] > 0 if d == 1 else edge[1] == 0 and edge[0] > 0
        if edge_zero:
            diagnostics["edge_zero"] += 1
        imbalances = []
        for price, (bid, ask) in fp.items():
            if d == 1 and ask > 0 and fp.get(price - 1, [0, 0])[0] > 0:
                imbalances.append(100 * ask / fp[price - 1][0])
            if d == -1 and bid > 0 and fp.get(price + 1, [0, 0])[1] > 0:
                imbalances.append(100 * bid / fp[price + 1][1])
        path = delta_paths.get(bar)
        recovery = None
        if path and not path[3] and tick_sums[bar] == [c["volume"], c["delta"]] and path[2] > path[1]:
            recovery = (path[0] - path[1]) / (path[2] - path[1]) if d == 1 else (path[2] - path[0]) / (path[2] - path[1])
        result.append(Candidate(bar, d, first[bar + 1], ticks[first[bar + 1]][2],
                                100 * d * c["delta"] / c["volume"] if c["volume"] else -100,
                                d * c["delta"], recovery, max(imbalances) if imbalances else None,
                                edge_zero, c["low"] - 1 if d == 1 else c["high"] + 1,
                                c["time"][:10]))
    return result, dict(diagnostics)


def actual_trades():
    signals, entries, exits = [], [], []
    with STATS.open(newline="") as f:
        for r in csv.DictReader(f):
            if r["instance"] != INSTANCE:
                continue
            if r["event"] == "signal": signals.append(r)
            if r["event"] == "entry_filled": entries.append(r)
            if r["event"] == "trade_closed": exits.append(r)
    return signals, entries, exits


def simulate(candidates, ticks, prices, tick_bar, first, *, edge=True, delta_pct=None,
             abs_min=None, abs_max=None, recovery=None, imbalance=None,
             macd_values=None, fixed=None, ratio=1.0, offset=1, start=2830, end=4060):
    """Approximate market-entry and stop/limit fills at first crossing trade."""
    taken = []
    locked_until = -1
    end_idx = first.get(end + 1, len(ticks))
    global _SESSION_ENDS
    if _SESSION_ENDS is None:
        _SESSION_ENDS = {}
        for i, t in enumerate(ticks):
            day, tod = t[5][:10], t[5][11:19]
            if tod >= "23:29:00" and day not in _SESSION_ENDS:
                _SESSION_ENDS[day] = i
    session_ends = _SESSION_ENDS
    for c in candidates:
        if c.bar < start or c.bar > end or c.bar <= locked_until:
            continue
        tm = c.entry_idx
        entry_time = ticks[tm][5]
        if tm >= end_idx or not ("07:00:00" <= entry_time[11:19] < "23:29:00"):
            continue
        if edge and not c.edge_zero: continue
        if delta_pct is not None and not c.delta_pct > delta_pct: continue
        if abs_min is not None and not c.abs_delta > abs_min: continue
        if abs_max is not None and abs_max > 0 and not c.abs_delta <= abs_max: continue
        if recovery is not None and (c.recovery is None or c.recovery < recovery): continue
        if imbalance is not None and (imbalance <= 0 or c.imbalance is None or c.imbalance < imbalance): continue
        if macd_values is not None and c.direction * macd_values[c.bar] <= 0: continue
        entry = c.entry_price
        if fixed is None:
            stop = c.stop_candle + (-offset + 1 if c.direction == 1 else offset - 1)
            risk = c.direction * (entry - stop)
            if risk <= 0: continue
            target = entry + c.direction * math.ceil(risk * ratio - 1e-10)
        else:
            sl, tp = fixed
            stop = entry - c.direction * sl
            target = entry + c.direction * tp
        # A first-price-crossing model, NOT an order-book or market-order simulator.
        daily_end = min(end_idx, session_ends.get(entry_time[:10], end_idx))
        future = prices[tm + 1:daily_end + 1]
        hit = np.flatnonzero(((future - target) * c.direction >= 0) | ((future - stop) * c.direction <= 0))
        if len(hit):
            xi = tm + 1 + int(hit[0]); exit_price = int(prices[xi])
        else:
            xi = min(daily_end, end_idx - 1); exit_price = int(prices[xi])
        pnl = c.direction * (exit_price - entry)
        taken.append((c.bar, entry, xi, int(tick_bar[xi]), pnl, ticks[xi][5][:10]))
        # A fill on the first print of a new candle can arrive before ATAS
        # calls OnCalculate for that candle. Then the last processed signal
        # bar is two bars behind chart_bar, not one.
        exit_chart_bar = int(tick_bar[xi])
        locked_until = exit_chart_bar if xi == first[exit_chart_bar] else exit_chart_bar + 1
    return taken


if __name__ == "__main__":
    bars, ticks, prices, tick_bar, first = load()
    candidates, diag = make_candidates(bars, ticks, first)
    signals, entries, exits = actual_trades()
    print("bars", len(bars), "ticks", len(ticks), "candidates", diag)
    print("actual", len(signals), len(entries), len(exits))
    baseline = simulate(candidates, ticks, prices, tick_bar, first)
    actual_bars = [int(x["bar"]) for x in signals]
    model_bars = [x[0] for x in baseline]
    print("model trades", len(baseline), "signal intersection", len(set(actual_bars) & set(model_bars)))
    print("first actual", actual_bars[:15])
    print("first model ", model_bars[:15])
    assert actual_bars == model_bars, "Entry timeline diverges from ATAS Replay"
    deviations = [row[4] - round(float(exit_event["last_trade_pnl_points"]) * 100)
                  for row, exit_event in zip(baseline, exits)]
    print("PnL fill deviations (ticks)", {d: deviations.count(d) for d in sorted(set(deviations))})
    assert max(map(abs, deviations)) <= 1, "Fill model diverges by more than one tick"
