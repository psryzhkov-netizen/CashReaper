"""Descriptive five-day fit, intentionally NOT an out-of-sample validation.

Run only after the train/holdout screen. Its candidates are hypotheses for a
new ATAS Replay, not production parameters or evidence of expected profit.
"""

import json
from collections import defaultdict

import offline_optimizer as o
from research_br_202612 import TEST, TRAIN, metrics


DAYS = TRAIN + TEST


def best_distinct(rows, limit=3):
    rows.sort(key=lambda row: (row[0], row[1]), reverse=True)
    seen = set()
    result = []
    for row in rows:
        if row[4] in seen:
            continue
        seen.add(row[4])
        result.append(row)
        if len(result) == limit:
            break
    return result


def cost_sensitivity(trades, commission_per_side=0.45):
    """PointValue is account currency per 1.00 price move per contract."""
    by_day = defaultdict(list)
    for row in trades:
        by_day[row[5]].append(row[4])

    def min_pf(point_value):
        round_trip_ticks = 200 * commission_per_side / point_value
        daily = []
        for day in DAYS:
            net = [p - round_trip_ticks for p in by_day[day]]
            wins = sum(max(p, 0) for p in net)
            losses = -sum(min(p, 0) for p in net)
            daily.append(wins / losses if losses else (float("inf") if wins else 0))
        return min(daily)

    low, high = 0.1, 100000.0
    for _ in range(60):
        mid = (low + high) / 2
        if min_pf(mid) > 1.6:
            high = mid
        else:
            low = mid
    return {"min_daily_net_pf_if_point_value_10": round(min_pf(10), 3),
            "required_point_value_for_net_daily_pf_gt_1_6": round(high, 2)}


def main():
    bars, ticks, prices, tick_bar, first = o.load()
    candidates, _ = o.make_candidates(bars, ticks, first)

    def screen(settings):
        trades = o.simulate(candidates, ticks, prices, tick_bar, first, **settings)
        result = metrics(trades, DAYS)
        if result["min_daily_n"] < 9 or result["n"] < 50:
            return None
        return result, trades

    first_stage = []
    for fast in range(7, 16, 2):
        for slow in range(200, 241, 5):
            for signal in range(58, 82, 5):
                histogram = o.macd(bars, fast, slow, signal)
                for absolute_min in range(160, 341, 10):
                    result = screen({"edge": False, "abs_min": absolute_min,
                                     "macd_values": histogram, "offset": 3, "ratio": 1})
                    if result is None:
                        continue
                    summary, trades = result
                    first_stage.append((summary["min_daily_pf"], summary["net_ticks"],
                                        (fast, slow, signal, absolute_min), summary,
                                        tuple(row[0] for row in trades)))
    print("LOCAL_MACD_ABS", json.dumps({
        "tested": 4275, "feasible": len(first_stage),
        "passing_gross_pf_every_day": sum(row[0] > 1.6 for row in first_stage),
        "top_distinct": [{"settings": row[2], "metrics": row[3]}
                         for row in best_distinct(first_stage)]}))

    histogram = o.macd(bars, 9, 200, 73)
    second_stage = []
    for absolute_min in range(180, 321, 5):
        for offset in range(1, 6):
            for ratio_step in range(10, 61):
                ratio = ratio_step / 20
                settings = {"edge": False, "abs_min": absolute_min,
                            "macd_values": histogram, "offset": offset, "ratio": ratio}
                result = screen(settings)
                if result is None:
                    continue
                summary, trades = result
                second_stage.append((summary["min_daily_pf"], summary["net_ticks"],
                                     (absolute_min, offset, ratio), summary,
                                     tuple(row[0] for row in trades)))
    winners = best_distinct(second_stage)
    output = []
    for row in winners:
        absolute_min, offset, ratio = row[2]
        trades = o.simulate(candidates, ticks, prices, tick_bar, first,
                            edge=False, abs_min=absolute_min,
                            macd_values=histogram, offset=offset, ratio=ratio)
        output.append({"settings": {"macd": [9, 200, 73], "abs_min": absolute_min,
                                    "edge": False, "candle_offset_ticks": offset,
                                    "take_profit_to_risk_ratio": ratio},
                       "gross_metrics": row[3], "cost_sensitivity": cost_sensitivity(trades)})
    print("LOCAL_RISK", json.dumps({
        "tested": 7395, "feasible": len(second_stage),
        "passing_gross_pf_every_day": sum(row[0] > 1.6 for row in second_stage),
        "top_distinct": output}))


if __name__ == "__main__":
    main()
