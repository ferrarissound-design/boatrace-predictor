"""python -m scripts.replay_shortlist [各日の最終コミット ...] で同じ3点ずつを比較。"""
import sys
from collections import Counter
from datetime import datetime

from boatrace.daily import deadline_of
from boatrace.model import shortlist_three
from scripts.replay_start import snapshot

DEV = "b1b976d 62cbf94 a85e11d ecb9200 d5ba36f 1c855bc 18ad401 ec09e54 0aad078".split()
TEST = "c8367fd 710d1c6 b8aa3cf".split()


def compare(revs):
    stats = Counter()
    dates = set()
    for rev in revs:
        today = snapshot(rev, "today")
        date = today["date"]
        if date in dates:
            raise ValueError("日付が重複しています")
        dates.add(date)
        for venue in today["venues"]:
            for race in venue["races"]:
                h = race.get("pred_live") or {}
                result = race.get("result") or {}
                order = result.get("order")
                if not order or not h.get("odds_at") or race.get("hold"):
                    continue
                deadline = deadline_of(date, race["deadline"])
                if not datetime.fromisoformat(h["at"]) <= datetime.fromisoformat(h["odds_at"]) < deadline:
                    continue
                items = h["picks"]["trifecta"]
                selected = shortlist_three(items)
                if not selected:
                    continue
                stats["n"] += 1
                for label, choices in (("base", [x["combo"] for x in items[:3]]), ("new", selected)):
                    if order in choices:
                        stats[label] += 1
                        stats[label + "_yen"] += result["trifecta_yen"]
    return stats


if __name__ == "__main__":
    if sys.argv[1:]:
        print(compare(sys.argv[1:]))
    else:
        print("選定", compare(DEV))
        print("検証", compare(TEST))
