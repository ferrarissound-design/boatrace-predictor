"""python -m scripts.replay_third で保存済みの締切前オッズと予想を再検証する。"""
import datetime as dt
import math
import sys
from collections import Counter

from boatrace.daily import deadline_of
from boatrace.predict import Predictor, adjust_third
from scripts.replay_start import snapshot


def replay(rev, today):
    pred = Predictor(live_boost=False)
    for key in ("st", "form"):
        data = snapshot(rev, "racer_" + key)
        if data["as_of"] >= today["date"]:
            raise ValueError("当日以降の成績が含まれています")
        setattr(pred, key, {int(k): v for k, v in data["ema"].items()})
    stats = Counter()
    for venue in today["venues"]:
        for race in venue["races"]:
            old = race.get("pred_live")
            result = race.get("result") or {}
            order = result.get("order")
            if not old or not order or old["model"] != pred.version or old.get("places_model") != pred.places_id:
                continue
            dl = deadline_of(today["date"], race["deadline"])
            if not old.get("odds_at") or not (dt.datetime.fromisoformat(old["at"])
                                              <= dt.datetime.fromisoformat(old["odds_at"]) < dl):
                continue
            boats = [b for b in race["boats"] if not b.get("scratched")]
            base = pred.race(boats, venue["jcd"], "live", old["weather"])
            recorded = base if old.get("start_adjustment") else pred.race(
                [dict(b, ex_st=None) for b in boats], venue["jcd"], "live", old["weather"])
            if recorded["p"] != old["p"]:
                raise ValueError(f"{rev}: 1着確率が一致しません")
            prices = (old.get("third_adjustment") or {}).get("prices") or {
                x["combo"]: x.get("odds") for x in old["picks"]["trifecta"]}
            new = adjust_third(base, prices)
            stats["eligible"] += 1
            if new is base:
                continue
            stats["n"] += 1
            key = tuple(int(w) - 1 for w in order.split("-"))
            for label, res in (("before", base), ("after", new)):
                stats[label + "_loss"] -= math.log(res["markets"][0][2][key])
                if any(x["combo"] == order for x in res["picks"]["trifecta"]):
                    stats[label + "_hits"] += 1
                    stats[label + "_yen"] += result["trifecta_yen"]
    if not stats["n"]:
        raise ValueError(f"{rev}: 評価対象なし")
    return stats


if __name__ == "__main__":
    dates = set()
    total = Counter()
    for rev in sys.argv[1:] or ("b1b976d", "62cbf94", "a85e11d", "ecb9200", "bf519e7"):
        today = snapshot(rev, "today")
        if today["date"] in dates:
            raise ValueError("同じ日の重複指定")
        dates.add(today["date"])
        day = replay(rev, today)
        print(today["date"], day, flush=True)
        total.update(day)
    print(total)
