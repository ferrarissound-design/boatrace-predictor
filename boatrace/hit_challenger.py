"""的中率比較用の確率モデル。公開中の通常予想には反映しない。

同じ締切前オッズ・同じ120通りで、現行の着順分布と市場の正規化逆数を
半々に混ぜる。欠場・欠測では比較そのものをスキップする。
"""
import json
from math import isfinite, log

import numpy as np

from .config import DATA
from .model import PERMS3
from .review import interval

COMBOS = tuple("-".join(str(i + 1) for i in key) for key in PERMS3)
LANES = tuple("123456")
VERSION = 1
MIN_DAYS, MIN_RACES = 14, 1000


def _distribution(values):
    if not isinstance(values, (list, tuple, np.ndarray)) or len(values) != len(COMBOS):
        return None
    if not all(isinstance(v, (int, float, np.number)) and not isinstance(v, bool)
               and isfinite(v) and v > 0 for v in values):
        return None
    x = np.asarray(values, dtype=float)
    total = x.sum()
    if not isfinite(total) or total <= 0:
        return None
    return x / total


def forecast(res, odds, timestamp):
    """完全な120組と正のモデル確率がある場合のみ比較案を保存する。"""
    quotes = odds.get("trifecta") or {}
    if set(quotes) != set(COMBOS):
        return None
    if not all(isinstance(o, (int, float)) and not isinstance(o, bool)
               and isfinite(o) and o >= 1 for o in quotes.values()):
        return None
    tri = res["markets"][0][2]
    if set(tri) != set(PERMS3):
        return None
    model = _distribution([tri[k] for k in PERMS3])
    market = _distribution([1 / quotes[k] for k in COMBOS])
    if model is None or market is None:
        return None
    # 実績は保存時の確率からだけ採点する。公開予想・期待値計算は変更しない。
    return dict(version=VERSION, odds_at=timestamp,
                model=np.maximum(np.round(model, 10), 1e-12).tolist(),
                market=np.maximum(np.round(market, 10), 1e-12).tolist())


def _picks(p):
    # 同値は120通りの固定順序。単勝は3連単の1着周辺分布を使う。
    win = p.reshape(6, 20).sum(axis=1)
    order = np.argsort(-p, kind="stable")[:6]
    return win, LANES[int(win.argmax())], [COMBOS[i] for i in order]


def score(out, version, pay, refunds, observed_order):
    """保存された同一公開版から採点。返還・特払い・着順不一致は除外。"""
    record = version.get("hit_challenger_v1") or {}
    if (refunds or version.get("hold") or record.get("version") != VERSION
            or not version.get("live") or not version.get("live_at")
            or not version.get("odds_at")
            or record.get("odds_at") != version["odds_at"]
            or version["odds_at"] < version["live_at"]):
        return
    if any(len(pay.get(k) or []) != 1 or pay.get(k + "_note")
           for k in ("win", "trifecta")):
        return
    winner, order = (pay[k][0]["combo"] for k in ("win", "trifecta"))
    if (order not in COMBOS or order != observed_order or winner != order[0]
            or any(pay[k][0]["yen"] <= 0 for k in ("win", "trifecta"))):
        return
    model, market = (_distribution(record.get(k)) for k in ("model", "market"))
    if model is None or market is None:
        return
    base = version["live"]
    if (len(base.get("trifecta") or []) != 6 or len(set(base["trifecta"])) != 6
            or any(c not in COMBOS for c in base["trifecta"])
            or len(base.get("win") or []) != 1 or base["win"][0] not in LANES):
        return
    y, t = LANES.index(winner), COMBOS.index(order)
    out["races"] = out.get("races", 0) + 1
    for name, p in (("current", model), ("blend", (model + market) / 2), ("market", market)):
        win, first, combos = _picks(p)
        if name == "current":
            first, combos = base["win"][0], base["trifecta"]
        row = out.setdefault(name, dict(first_hits=0, tri_hits=0, first_loss=0., tri_loss=0.))
        row["first_hits"] += int(first == winner)
        row["tri_hits"] += int(order in combos)
        row["first_loss"] -= log(win[y])
        row["tri_loss"] -= log(p[t])


def summarize(days):
    """日単位の対応差で判定。探索期間とは別の将来データが十分たまるまで採用しない。"""
    days = {date: row for date, row in days.items() if row.get("races")}
    n = sum(r["races"] for r in days.values())
    result = dict(days=len(days), races=n, eligible=False)
    if not n:
        return result
    for name in ("current", "blend", "market"):
        result[name] = {k: sum(row[name][k] for row in days.values()) / n
                        for k in ("first_hits", "tri_hits", "first_loss", "tri_loss")}
    intervals = {}
    for k in ("first_hits", "tri_hits", "first_loss", "tri_loss"):
        paired = {d: (v["races"], v["blend"][k]-v["current"][k]) for d, v in days.items()}
        intervals[k] = interval(paired, decimals=6)
    result["paired95"] = intervals
    # 的中率を落とさず、片方は日別の不確実性も含め改善、確率誤差も悪化しない。
    result["eligible"] = (len(days) >= MIN_DAYS and n >= MIN_RACES
                         and all(intervals[k][0] >= 0 for k in ("first_hits", "tri_hits"))
                         and any(intervals[k][0] > 0 for k in ("first_hits", "tri_hits"))
                         and all(intervals[k][1] <= 0 for k in ("first_loss", "tri_loss")))
    return result


def report(data=DATA):
    days = {}
    for path in sorted((data / "history").glob("????-??.json")):
        for date, day in json.loads(path.read_text())["days"].items():
            if day.get("hit_challenger_v1"):
                days[date] = day["hit_challenger_v1"]
    return summarize(days)


if __name__ == "__main__":
    print(json.dumps(report(), indent=2, ensure_ascii=False, allow_nan=False))
