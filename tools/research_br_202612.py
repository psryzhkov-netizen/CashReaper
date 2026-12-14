"""Reproducible five-day parameter screen; prints train/holdout diagnostics."""

import json
import math
import random
from collections import defaultdict

import numpy as np

import offline_optimizer as o


TRAIN = ("2026-12-07", "2026-12-08", "2026-12-09")
TEST = ("2026-12-10", "2026-12-11")


def metrics(trades, days):
    by_day = defaultdict(list)
    for row in trades:
        if row[5] in days:
            by_day[row[5]].append(row[4])
    detail = {}
    for day in days:
        pnls = by_day[day]
        gp = sum(max(p, 0) for p in pnls)
        gl = -sum(min(p, 0) for p in pnls)
        detail[day] = {"n": len(pnls), "net_ticks": gp - gl,
                       "pf": round(gp / gl, 3) if gl else (99 if gp else 0)}
    all_pnls = [p for v in by_day.values() for p in v]
    gp = sum(max(p, 0) for p in all_pnls)
    gl = -sum(min(p, 0) for p in all_pnls)
    return {"n": len(all_pnls), "net_ticks": gp - gl,
            "pf": round(gp / gl, 3) if gl else (99 if gp else 0),
            "min_daily_pf": min(v["pf"] for v in detail.values()),
            "min_daily_n": min(v["n"] for v in detail.values()), "days": detail}


def rank(train):
    if train["min_daily_n"] < 6 or train["n"] < 30:
        return -1e8
    return min(train["min_daily_pf"], 10) + 0.001 * train["net_ticks"] + 0.0001 * train["n"]


def run():
    bars, ticks, prices, tick_bar, first = o.load()
    candidates, diag = o.make_candidates(bars, ticks, first)
    actual_signals, actual_entries, actual_exits = o.actual_trades()

    def evaluate(params):
        trades = o.simulate(candidates, ticks, prices, tick_bar, first, **params)
        return metrics(trades, TRAIN), metrics(trades, TEST), trades

    base = evaluate({})
    print("BASELINE", json.dumps({"train": base[0], "test": base[1]}, ensure_ascii=False))
    print("RECONCILIATION", json.dumps({"actual": len(actual_signals), "model": len(base[2]),
        "common_signals": len({int(x["bar"]) for x in actual_signals} & {x[0] for x in base[2]}),
        "actual_total_ticks": round(sum(float(x["last_trade_pnl_points"]) * 100 for x in actual_exits)),
        "model_total_ticks": sum(x[4] for x in base[2])}))

    results = {}
    imbalance_points = {0, 1, 10000}
    recovery_points = {0.0, 1.0}
    for candidate in candidates:
        if candidate.imbalance is not None:
            boundary = math.floor(candidate.imbalance) + 1
            if 1 <= boundary <= 10000:
                imbalance_points.add(boundary)
        if candidate.recovery is not None:
            value = candidate.recovery
            recovery_points.add(value)
            recovery_points.add(math.nextafter(value, 1.0))
    tests = {
        "delta_pct": [(v, {"delta_pct": v}) for v in range(101)],
        "abs_min": [(v, {"abs_min": v}) for v in range(1001)],
        "abs_max": [(v, {"abs_min": 0, "abs_max": v}) for v in range(1, 1001)],
        "recovery": [(v, {"recovery": v}) for v in sorted(recovery_points)],
        "imbalance": [(v, {"imbalance": v}) for v in sorted(imbalance_points)],
    }
    for name, grid in tests.items():
        rows = []
        seen = set()
        for value, params in grid:
            tr, te, trades = evaluate(params)
            signature = tuple(x[0] for x in trades)
            if signature in seen:
                continue
            seen.add(signature)
            rows.append((rank(tr), value, tr, te, params))
        rows.sort(key=lambda x: x[0], reverse=True)
        results[name] = rows
        top = [{"value": x[1], "train": x[2], "test": x[3]} for x in rows[:3]]
        print("SINGLE", name, "grid", len(grid), "effective", len(rows), json.dumps(top))

    # Search all MACD three-period combinations in a reproducible space-filling
    # sample, then refine the best train combinations in their local neighborhood.
    rng = random.Random(20261214)
    triples = {(64, 144, 36)}
    for _ in range(1800):
        f = rng.randint(2, 120)
        s = rng.randint(f + 1, 240)
        sig = rng.randint(2, 80)
        triples.add((f, s, sig))
    macd_rows = []
    for f, s, sig in sorted(triples):
        val = o.macd(bars, f, s, sig)
        tr, te, trades = evaluate({"macd_values": val})
        macd_rows.append((rank(tr), (f, s, sig), tr, te, tuple(x[0] for x in trades)))
    macd_rows.sort(key=lambda x: x[0], reverse=True)
    for _, (f, s, sig), _, _, _ in macd_rows[:12]:
        for df in (-4, -2, 0, 2, 4):
            for ds in (-6, -3, 0, 3, 6):
                for dsi in (-4, -2, 0, 2, 4):
                    ff, ss, ssig = f + df, s + ds, sig + dsi
                    if ff < 2 or ss <= ff or ss > 240 or ssig < 2 or ssig > 80 or (ff, ss, ssig) in triples:
                        continue
                    triples.add((ff, ss, ssig))
                    val = o.macd(bars, ff, ss, ssig)
                    tr, te, trades = evaluate({"macd_values": val})
                    macd_rows.append((rank(tr), (ff, ss, ssig), tr, te, tuple(x[0] for x in trades)))
    macd_rows.sort(key=lambda x: x[0], reverse=True)
    unique_macd = []
    seen_signatures = set()
    for row in macd_rows:
        if row[4] in seen_signatures:
            continue
        seen_signatures.add(row[4])
        unique_macd.append(row)
    macd_rows = unique_macd
    results["macd"] = macd_rows
    print("MACD", "tested", len(triples), "distinct", len(macd_rows), json.dumps([{"value": x[1], "train": x[2], "test": x[3]} for x in macd_rows[:3]]))

    # Treat a min/max pair as a two-parameter filter; all 0..1000 integer
    # settings are represented by observed change points of candidate delta.
    min_grid = sorted({0, 1000} | {max(0, min(1000, c.abs_delta)) for c in candidates})
    max_grid = sorted({1, 1000} | {max(1, min(1000, c.abs_delta)) for c in candidates})
    pair_rows = []
    for amin in min_grid:
        for amax in max_grid:
            if amax <= amin:
                continue
            tr, te, trades = evaluate({"abs_min": amin, "abs_max": amax})
            score = rank(tr)
            if score > -1e7:
                pair_rows.append((score, (amin, amax), tr, te))
    pair_rows.sort(key=lambda x: x[0], reverse=True)
    print("ABS_PAIR", "effective_grid", len(min_grid) * len(max_grid), "feasible", len(pair_rows),
          json.dumps([{"value": x[1], "train": x[2], "test": x[3]} for x in pair_rows[:3]]))
    results["abs_pair"] = pair_rows

    # Random joint configurations; choose only on the first three dates.
    # The final two dates are reported but never included in the score.
    joint = []
    macd_top = [x[1] for x in macd_rows[:50]]
    for _ in range(6000):
        params = {"edge": rng.choice([False, True])}
        for key in ("delta_pct", "recovery", "imbalance"):
            if rng.random() < 0.55:
                row = rng.choice(results[key][:min(30, len(results[key]))])
                params[key] = row[1]
        if rng.random() < 0.7:
            if rng.random() < 0.5 and pair_rows:
                amin, amax = rng.choice(pair_rows[:min(50, len(pair_rows))])[1]
                params.update(abs_min=amin, abs_max=amax)
            else:
                params["abs_min"] = rng.choice(results["abs_min"][:30])[1]
        if rng.random() < 0.5:
            macd_triple = rng.choice(macd_top)
            params["macd_values"] = o.macd(bars, *macd_triple)
        protection = rng.choice([None, (10, 15), (12, 18), (15, 20), (18, 24), (20, 30), (25, 30), (30, 40)])
        if protection:
            params["fixed"] = protection
        else:
            params["ratio"] = rng.choice([0.75, 1, 1.25, 1.5, 1.75, 2, 2.5, 3])
            params["offset"] = rng.choice([1, 2, 3])
        tr, te, trades = evaluate(params)
        info = {k: v for k, v in params.items() if k != "macd_values"}
        if "macd_values" in params:
            info["macd"] = macd_triple
        joint.append((rank(tr), info, tr, te))
    joint.sort(key=lambda x: x[0], reverse=True)
    print("JOINT", json.dumps([{"settings": x[1], "train": x[2], "test": x[3]} for x in joint[:10]]))


if __name__ == "__main__":
    run()
