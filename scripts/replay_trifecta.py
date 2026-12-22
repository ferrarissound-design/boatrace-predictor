"""python -m scripts.replay_trifecta。保存された締切前予想を日付順に再生（速報ベース）。"""
import datetime as dt
import sys
from collections import Counter

from boatrace import trifecta
from boatrace.daily import deadline_of
from scripts.replay_shortlist import DEV, TEST
from scripts.replay_start import snapshot


def replay(revs):
    days = {}
    for rev in revs:
        today = snapshot(rev, "today")
        date = today["date"]
        if days and date <= max(days):
            raise ValueError("各日の保存版を日付の昇順で1つずつ指定してください")
        strategies = trifecta.strategies(days, date)
        rows = []
        for venue in today["venues"]:
            jcd = venue["jcd"]
            for race in venue["races"]:
                h = race.get("pred_live") or {}
                result = race.get("result") or {}
                if not result.get("order") or not h.get("odds_at") or race.get("hold"):
                    continue
                deadline = deadline_of(date, race["deadline"])
                if not dt.datetime.fromisoformat(h["at"]) <= dt.datetime.fromisoformat(h["odds_at"]) < deadline:
                    continue
                plan = trifecta.forecast(h["picks"]["trifecta"], h["p"], h.get("uncertainty"), strategies[jcd])
                if not plan:
                    continue
                pay = dict(trifecta=[dict(combo=result["order"], yen=result["trifecta_yen"])])
                saved = trifecta.score(plan, pay, set())
                rows.append(dict(j=jcd, tri_v1=saved))
        days[date] = dict(list=rows)
    return days


def summarize(days):
    totals = Counter()
    for day in days.values():
        for race in day["list"]:
            saved = race["tri_v1"]
            totals["races"] += 1
            totals[saved["scope"]] += 1
            scores = saved["scores"]
            totals["action_" + str(scores["auto"][0])] += 1
            compared = dict(scores)
            if "reduced" in scores and scores["reduced"][0] != scores["auto"][0]:
                totals["limited"] += 1
                totals["limited_net"] += (scores["reduced"][1] - 100*scores["reduced"][0]) - (scores["auto"][1] - 600)
            if scores["auto"][0]:
                for key in ("selected", "six"):
                    compared[key + "_paired"] = scores[key]
            for name, (n, yen, hit) in compared.items():
                if n:
                    totals[name, "races"] += 1
                    totals[name, "points"] += n
                    totals[name, "yen"] += yen
                    totals[name, "hits"] += hit
            totals[saved["risk"], "races"] += 1
            totals[saved["risk"], "miss"] += 1 - scores["six"][2]
    return totals


def report(days):
    stats = summarize(days)
    print(f"対象 {stats['races']}R、場別変更 {stats['venue']}R、全国変更 {stats['global']}R")
    print("自動判定", {n: stats[f"action_{n}"] for n in (0, 3, 6)})
    print(f"6点抑制 {stats['limited']}R、収支差 {stats['limited_net']:+,}円")
    for name in (*trifecta.METHODS, "selected", "six", "extra", "auto", "reduced", "selected_paired", "six_paired"):
        n, hits, points, yen = (stats[name, k] for k in ("races", "hits", "points", "yen"))
        if n:
            print(f"{name} {hits}/{n} ({hits/n:.2%})  {yen:,}円 / {points*100:,}円 ({yen/points:.2f}%)")
    for risk in ("high", "mid", "low"):
        n = stats[risk, "races"]
        if n:
            print(f"{risk} 6点不的中 {stats[risk, 'miss']}/{n} ({stats[risk, 'miss']/n:.2%})")


if __name__ == "__main__":
    if sys.argv[1:]:
        report(replay(sys.argv[1:]))
    else:
        days = replay(DEV + TEST + ["4f3760c"])
        for name, subset in (("設計", list(days)[:len(DEV)]), ("後半", list(days)[len(DEV):])):
            print(name)
            report({date: days[date] for date in subset})
