"""回収率重視。前日までの的中時の払戻で直前オッズを割り引く。"""
import datetime as dt
import json
from bisect import bisect_right
from collections import defaultdict

MIN_HITS = 10
MIN_EV = 1.10


def bucket(bt, ev):
    return bt, bisect_right((1.5, 2., 3.), ev)


def factors(history, date):
    """券種・期待値帯別の実払戻合計 / 取得時の想定払戻合計。返還は除外。"""
    end = dt.date.fromisoformat(date)
    start = (end - dt.timedelta(days=30)).isoformat()
    totals = defaultdict(lambda: [0, 0., 0])
    for path in history.glob("????-??.json"):
        if not start[:7] <= path.stem <= date[:7]:
            continue
        for day, data in json.loads(path.read_text())["days"].items():
            if not start <= day < date:
                continue
            for race in data.get("list", []):
                minutes = race.get("odds_min")
                if minutes is not None and minutes < 0:
                    continue
                for bt, items in race.get("vp", {}).items():
                    for _, _, odds, ev, yen, hit in items:
                        if hit and odds > 0:
                            entry = totals[bucket(bt, ev)]
                            entry[0] += 1
                            entry[1] += 100 * odds
                            entry[2] += yen
    return {key: min(1., paid / quoted) for key, (n, quoted, paid) in totals.items()
            if n >= MIN_HITS}


def return_picks(value, rates):
    """既存候補を絞り、補正後の期待値順にする。標本不足は見送り。"""
    out = {}
    for bt, items in value.items():
        selected = []
        for item in items:
            rate = rates.get(bucket(bt, item["ev"]), 0.)
            ev = item["ev"] * rate
            if ev >= MIN_EV:
                selected.append(dict(item, ev=round(ev, 3), adjusted_odds=round(item["odds"] * rate, 2)))
        out[bt] = sorted(selected, key=lambda x: -x["ev"])
    return out
