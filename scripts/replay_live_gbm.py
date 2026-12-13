"""保存済みの締切前の展示・気象・展示STを使った直前モデルの比較。"""
import datetime as dt
import json
import math
from collections import Counter

from boatrace.config import WORK
from boatrace.daily import deadline_of, quick_hits
from boatrace.predict import Predictor, adjust_third
from scripts.replay_start import snapshot


def score(res, order, stats):
    key = tuple(int(w) - 1 for w in order.split("-"))
    markets, win = res["markets"]
    stats.update(quick_hits(res["picks"], order))
    stats["races"] += 1
    stats["first_loss"] -= math.log(win[key[0]])
    stats["third_loss"] -= math.log(markets[2][key])


def replay():
    base = Predictor(live_boost=False)
    new = Predictor()
    if not new.live_trees:
        raise ValueError("直前補正が読み込まれていません")
    # 学習最終日までのコース成績で固定。当日以降の成績を持ち込まない。
    new.morning.state = snapshot("7f94dd0", "racer_course")
    totals = {k: Counter() for k in ("base", "new", "odds_base", "odds_new")}
    for rev in ("b1b976d", "62cbf94", "a85e11d", "ecb9200", "1fcf49e"):
        t = snapshot(rev, "today")
        if max([new.morning.state["through"], *new.morning.state["days"]]) >= t["date"]:
            raise ValueError("コース成績が検証期間に重なっています")
        for attr in ("form", "st"):
            data = snapshot(rev, "racer_" + attr)
            if data["as_of"] >= t["date"]:
                raise ValueError("選手成績が当日以降を含んでいます")
            for pred in (base, new):
                setattr(pred, attr, {int(k): v for k, v in data["ema"].items()})
        for v in t["venues"]:
            for r in v["races"]:
                old = r.get("pred_live")
                order = (r.get("result") or {}).get("order")
                if not order or not old or old["model"] != base.version or old.get("places_model") != base.places_id:
                    continue
                deadline = deadline_of(t["date"], r["deadline"])
                at = dt.datetime.fromisoformat(old["at"])
                if at >= deadline:
                    continue
                boats = [b for b in r["boats"] if not b.get("scratched")]
                args = v["jcd"], "live", old["weather"]
                a = base.race(boats, *args)
                recorded = a if old.get("start_adjustment") else base.race([dict(b, ex_st=None) for b in boats], *args)
                if recorded["p"] != old["p"]:
                    raise ValueError(f"{rev}: 保存予想を再現できません")
                b = new.race(boats, *args)
                score(a, order, totals["base"])
                score(b, order, totals["new"])
                if not old.get("odds_at") or not at <= dt.datetime.fromisoformat(old["odds_at"]) < deadline:
                    continue
                prices = (old.get("third_adjustment") or {}).get("prices") or {
                    x["combo"]: x.get("odds") for x in old["picks"]["trifecta"]}
                aa, bb = adjust_third(a, prices), adjust_third(b, prices)
                if aa is not a and bb is not b:
                    score(aa, order, totals["odds_base"])
                    score(bb, order, totals["odds_new"])
    for stats in totals.values():
        for metric in ("first_loss", "third_loss"):
            stats[metric] /= stats["races"]
    return totals


if __name__ == "__main__":
    report = json.dumps(replay(), indent=2, allow_nan=False)
    WORK.mkdir(exist_ok=True)
    (WORK / "live_replay.json").write_text(report + "\n")
    print(report)
