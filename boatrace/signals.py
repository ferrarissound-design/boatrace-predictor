"""締切前に観測したオッズ変化と風向コードの学習。予想日より前の確定分だけを使う。"""
from bisect import bisect_right
import datetime as dt

import numpy as np


def empty():
    return dict(days=[], wind={}, drops={})


def rank(p, references):
    """単勝1番手の予測確率と、比較できる別予測との一致度。"""
    i = int(np.argmax(p))
    level = bisect_right([.45, .60, .75], p[i])
    if any(np.argmax(other) != i for other in references):
        level = max(0, level-1)
    if not references:
        level = min(level, 2)
    return "CBAS"[level]


def snapshot(history, at, updated, selected, odds):
    if history and history[-1]["at"] >= at:
        return history
    quotes = {}
    for bt, items in selected.items():
        wanted = {x["combo"] for x in items}
        for prior in history:
            wanted.update(prior["quotes"].get(bt, {}))
        offered = odds.get(bt) or {}
        quotes[bt] = {c: offered[c] for c in sorted(wanted) if offered.get(c, 0) > 0}
    if history and history[-1]["updated"] == updated and history[-1]["quotes"] == quotes:
        return history
    return (history + [dict(at=at, updated=updated, quotes=quotes)])[-5:]


def drop_key(bt, o, minutes):
    return f"{bt}/{bisect_right([10, 30, 100], o)}/{bisect_right([5, 10, 15], minutes)}"


def movements(history, deadline):
    initial = {}
    for point in history:
        minutes = (deadline - dt.datetime.fromisoformat(point["at"])).total_seconds()/60
        if minutes <= 0:
            continue
        for bt, quotes in point["quotes"].items():
            for combo, o in quotes.items():
                if o <= 0:
                    continue
                record = initial.setdefault((bt, combo), [o, minutes, 0, o])
                record[2] += 1
                record[3] = o
    return initial


def risk(history, deadline, state):
    out = {}
    for (bt, c), (first, minutes, _, _) in movements(history, deadline).items():
        n, drops = state["drops"].get(drop_key(bt, first, minutes), [0, 0])
        if n >= 30:
            out.setdefault(bt, {})[c] = [n, drops]
    return out


def wind_key(jcd, weather):
    code = (weather or {}).get("wind_dir_code")
    wind = (weather or {}).get("wind")
    if code is None or not wind or wind < 1:
        return None
    return f"{jcd}/{code}"


def wind_prediction(state, jcd, weather, p):
    """同じ場・風向の各枠の予測残差を100レース分の事前値で縮小。"""
    key = wind_key(jcd, weather)
    if not key:
        return None
    n, sums = state["wind"].get(key, [0, [0.] * 6])
    result = dict(code=weather["wind_dir_code"], n=n)
    if n >= 20:
        raw = np.asarray(p)
        adjusted = np.where(raw > 0, np.maximum(raw + np.asarray(sums)/(100+n), .0001), 0)
        result["p"] = (adjusted / adjusted.sum()).round(5).tolist()
    return result


def learn(state, jcd, weather, p, winner, history, deadline):
    key = wind_key(jcd, weather)
    if key and p and winner in range(1, 7):
        row = state["wind"].setdefault(key, [0, [0.] * 6])
        row[0] += 1
        for i, prob in enumerate(p):
            row[1][i] += int(i+1 == winner) - prob
    for (bt, _), (initial, minutes, n, last) in movements(history, deadline).items():
        if n >= 2:
            counts = state["drops"].setdefault(drop_key(bt, initial, minutes), [0, 0])
            counts[0] += 1
            counts[1] += int(last <= .8 * initial)
