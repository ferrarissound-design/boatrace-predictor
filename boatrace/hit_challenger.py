"""的中率比較用の確率モデル。公開中の通常予想には反映しない。

同じ締切前オッズ・同じ120通りで、現行の着順分布と市場の正規化逆数を
半々に混ぜる。欠場・欠測では比較そのものをスキップする。
"""
import json
from math import isfinite, log

import numpy as np
from scipy.stats import binomtest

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
    saved = dict(version=VERSION, odds_at=timestamp,
                 model=np.maximum(np.round(model, 10), 1e-12).tolist(),
                 market=np.maximum(np.round(market, 10), 1e-12).tolist())
    base = [x["combo"] for x in res["picks"]["trifecta"]]
    # 変更がない場合も6点を保存し、試験開始前の旧版と区別する。
    saved["conditional_v1"] = conditional_picks(base, _distribution(saved["model"]),
                                                _distribution(saved["market"]))
    return saved


def _picks(p):
    # 同値は120通りの固定順序。単勝は3連単の1着周辺分布を使う。
    win = p.reshape(6, 20).sum(axis=1)
    order = np.argsort(-p, kind="stable")[:6]
    return win, LANES[int(win.argmax())], [COMBOS[i] for i in order]


def conditional_picks(base, model, market):
    """公開6点の1着がモデル本命に集中し、市場で別艇が10ポイント以上上回る時だけ6点目を替える。"""
    picks = list(base)
    head = model.reshape(6, 20).sum(axis=1).argmax()
    if len(picks) != 6 or any(c[0] != LANES[head] for c in picks):
        return picks
    by_head = market.reshape(6, 20)
    win = by_head.sum(axis=1)
    favorite = win.argmax()
    # 10ポイントちょうどの和差で生じる浮動小数点誤差を許容。同値はCOMBOS順。
    if win[favorite] - win[head] >= .10 - 1e-15:
        picks[-1] = COMBOS[20 * favorite + by_head[favorite].argmax()]
    return picks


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
    win_yen, tri_yen = (pay[k][0]["yen"] for k in ("win", "trifecta"))
    base_win = int(base["win"][0] == winner)
    base_tri = int(order in base["trifecta"])
    differences = {}
    out["races"] = out.get("races", 0) + 1
    for name, p in (("current", model), ("blend", (model + market) / 2), ("market", market)):
        win, first, combos = _picks(p)
        if name == "current":
            first, combos = base["win"][0], base["trifecta"]
        row = out.setdefault(name, dict(first_hits=0, tri_hits=0, first_loss=0., tri_loss=0.,
                                        first_yen=0, tri_yen=0))
        first_hit, tri_hit = int(first == winner), int(order in combos)
        row["first_hits"] += first_hit
        row["tri_hits"] += tri_hit
        row["first_yen"] += first_hit * win_yen
        row["tri_yen"] += tri_hit * tri_yen
        row["first_loss"] -= log(win[y])
        row["tri_loss"] -= log(p[t])
        if name == "blend":
            differences["first"] = (first_hit - base_win) * win_yen
            differences["tri"] = (tri_hit - base_tri) * tri_yen

    # 当時の公開版に同じルールで作った6点がある分だけ。旧版への後付けはしない。
    saved = record.get("conditional_v1")
    if saved and saved == conditional_picks(base["trifecta"], model, market):
        trial = out.setdefault("conditional", dict(races=0, changed=0, current_hits=0, trial_hits=0,
                                                   current_yen=0, trial_yen=0))
        trial["races"] += 1
        trial["changed"] += int(saved != base["trifecta"])
        alternative = int(order in saved)
        trial["current_hits"] += base_tri
        trial["trial_hits"] += alternative
        trial["current_yen"] += base_tri * tri_yen
        trial["trial_yen"] += alternative * tri_yen
        differences["conditional"] = (alternative - base_tri) * tri_yen
    return {k: v for k, v in differences.items() if v}


def _conditional_summary(days):
    rows = {d: r["conditional"] for d, r in days.items() if r.get("conditional", {}).get("races")}
    total = {k: sum(row[k] for row in rows.values())
             for k in ("races", "changed", "current_hits", "trial_hits", "current_yen", "trial_yen")}
    diff = {d: (r["races"], r["trial_hits"] - r["current_hits"]) for d, r in rows.items()}
    bounds = interval(diff, decimals=None)
    # 確率分布・単勝は変わらず、3連単6点の的中差だけが検証対象。
    # 少数の入替がすべて的中すると、変更のない日を含む区間だけでは過大評価しうる。
    wins = sum(delta > 0 for _, delta in diff.values())
    losses = sum(delta < 0 for _, delta in diff.values())
    sign_p = binomtest(wins, wins + losses).pvalue if wins + losses else None
    eligible = (len(rows) >= MIN_DAYS and total["races"] >= MIN_RACES and bounds[0] > 0
                and wins > losses and sign_p <= .05)
    return dict(total, days=len(rows), paired95=bounds, eligible=eligible,
                days_won=wins, days_lost=losses, sign_p=sign_p)


def summarize(days):
    """日単位の対応差で判定。探索期間とは別の将来データが十分たまるまで採用しない。"""
    days = {date: row for date, row in sorted(days.items()) if row.get("races")}
    n = sum(r["races"] for r in days.values())
    result = dict(days=len(days), races=n, eligible=False, min_days=MIN_DAYS, min_races=MIN_RACES,
                  conditional=_conditional_summary(days))
    if not n:
        return result
    names = ("current", "blend", "market")
    # 払戻額のない旧集計を0円扱いせず、比較する全方式でそろった日を使う。
    paid = [r for r in days.values()
            if all("first_yen" in r[name] and "tri_yen" in r[name] for name in names)]
    result["paid_races"] = sum(r["races"] for r in paid)
    for name in names:
        result[name] = {k: sum(row[name][k] for row in days.values()) / n
                        for k in ("first_hits", "tri_hits", "first_loss", "tri_loss")}
        if paid:
            for kind, points in (("first", 1), ("tri", 6)):
                yen = sum(row[name][kind + "_yen"] for row in paid)
                result[name][kind + "_roi"] = yen / (100 * points * result["paid_races"])
    intervals = {}
    for k in ("first_hits", "tri_hits", "first_loss", "tri_loss"):
        paired = {d: (v["races"], v["blend"][k]-v["current"][k]) for d, v in days.items()}
        intervals[k] = interval(paired, decimals=None)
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
