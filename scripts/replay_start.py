"""python -m scripts.replay_start で締切前の直前予想を再検証。Git履歴が必要。"""
import datetime as dt
import json
import math
import subprocess
import sys
from collections import Counter

from boatrace.daily import deadline_of, quick_hits
from boatrace.predict import Predictor


def snapshot(rev, name):
    return json.loads(subprocess.check_output(["git", "show", f"{rev}:site/data/{name}.json"]))


def replay(rev):
    today = snapshot(rev, "today")
    pred = Predictor(live_boost=False)
    for key, name in [("st", "racer_st"), ("form", "racer_form")]:
        data = snapshot(rev, name)
        assert data["as_of"] < today["date"]
        setattr(pred, key, {int(k): v for k, v in data["ema"].items()})
    totals = [Counter(), Counter()]
    for venue in today["venues"]:
        for race in venue["races"]:
            old = race.get("pred_live")
            order = (race.get("result") or {}).get("order")
            if not old or not order or old["model"] != pred.version or old.get("places_model") != pred.places_id:
                continue
            if dt.datetime.fromisoformat(old["at"]) >= deadline_of(today["date"], race["deadline"]):
                continue
            boats = [b for b in race["boats"] if not b.get("scratched")]
            new = pred.race(boats, venue["jcd"], "live", old["weather"])
            baseline = pred.race([dict(b, ex_st=None) for b in boats], venue["jcd"], "live", old["weather"])
            recorded = new if old.get("start_adjustment") else baseline
            if recorded["p"] != old["p"]:
                raise ValueError(f"{rev}: 保存された1着確率を再現できません")
            for stats, result in zip(totals, (baseline, new)):
                stats.update(quick_hits(result["picks"], order))
                stats["n"] += 1
                stats["loss"] -= math.log(max(result["p"][int(order[0])-1], 1e-8))
    return totals


if __name__ == "__main__":
    combined = [Counter(), Counter()]
    dates = set()
    for rev in sys.argv[1:] or ("b1b976d", "62cbf94", "a85e11d", "aac8914"):
        date = snapshot(rev, "today")["date"]
        if date in dates:
            raise ValueError("同じ日の重複指定")
        dates.add(date)
        totals = replay(rev)
        if not totals[0]["n"]:
            raise ValueError(f"{rev}: 現行モデルと一致する評価対象なし")
        print(rev, totals)
        for overall, day in zip(combined, totals):
            overall.update(day)
    print(combined)
