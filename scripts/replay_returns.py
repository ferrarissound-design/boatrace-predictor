"""python -m scripts.replay_returns で前日までの履歴から日別に再計算する。"""
import json
from collections import Counter

from boatrace.config import DATA
from boatrace.returns import factors, return_picks


def replay(history):
    for path in sorted(history.glob("????-??.json")):
        for date, data in sorted(json.loads(path.read_text())["days"].items()):
            rates = factors(history, date)
            totals = Counter()
            for race in data.get("list", []):
                if "vp" not in race:
                    continue
                totals["races"] += 1
                value = {bt: [dict(combo=c, p=p, odds=o, ev=ev) for c, p, o, ev, _, _ in items]
                         for bt, items in race["vp"].items()}
                selected = return_picks(value, rates)
                if not any(selected.values()):
                    totals["skip"] += 1
                for bt, items in race["vp"].items():
                    chosen = {x["combo"] for x in selected[bt]}
                    for combo, _, _, _, yen, _ in items:
                        totals["base_points"] += 1
                        totals["base_yen"] += yen
                        if combo in chosen:
                            totals["points"] += 1
                            totals["yen"] += yen
                            totals["largest"] = max(totals["largest"], yen)
            if totals:
                print(date, dict(totals))


if __name__ == "__main__":
    replay(DATA / "history")
