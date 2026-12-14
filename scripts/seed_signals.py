"""過去に公開した締切前の予想だけから初期集計を作る。公式サイトには接続しない。"""
from collections import defaultdict
import json
import subprocess

from boatrace import signals
from boatrace.config import DATA, WORK
from boatrace.daily import deadline_of


def build():
    commits = subprocess.check_output(
        ["git", "log", "--reverse", "--format=%H", "--since=2026-12-06T00:00:00+09:00",
         "origin/main", "--", "site/data/today.json"], text=True).splitlines()
    settled = json.loads((DATA / "history/2026-12.json").read_text())["days"]
    tracks = defaultdict(list)
    final = {}
    for commit in commits:
        day = json.loads(subprocess.check_output(["git", "show", commit + ":site/data/today.json"]))
        date = day["date"]
        if date not in settled or date > "2026-12-13":
            continue
        for v in day.get("venues", []):
            for r in v["races"]:
                key = (date, v["jcd"], r["rno"])
                pred = r.get("pred_live")
                if r.get("hold") or any(b.get("sub") or b.get("scratched") for b in r["boats"]):
                    final.pop(key, None)
                    tracks.pop(key, None)
                    continue
                if not pred:
                    continue
                dl = deadline_of(date, r["deadline"])
                if pred["at"] >= dl.isoformat():
                    continue
                final[key] = (pred, dl)
                at = pred.get("odds_at")
                if not at or at >= dl.isoformat() or not pred.get("value_picks"):
                    continue
                quotes = {}
                for source in (pred["picks"], pred["value_picks"]):
                    for bt, items in source.items():
                        quotes.setdefault(bt, {}).update({x["combo"]: x["odds"] for x in items if x.get("odds")})
                if not tracks[key] or tracks[key][-1]["at"] < at:
                    tracks[key].append(dict(at=at, quotes=quotes))
    state = signals.empty()
    for date, day in sorted(settled.items()):
        if date > "2026-12-13":
            continue
        for r in day["list"]:
            key = date, r["j"], r["r"]
            if not r.get("o") or key not in final or not r.get("l"):
                continue
            pred, dl = final[key]
            signals.learn(state, r["j"], pred.get("weather"), pred["p"],
                          int(r["o"].split("-")[0]), tracks[key], dl)
        state["days"].append(date)
    return state


if __name__ == "__main__":
    state = build()
    print(len(state["wind"]), sum(x[0] for x in state["wind"].values()),
          len(state["drops"]), sum(x[0] for x in state["drops"].values()))
    WORK.mkdir(exist_ok=True)
    (WORK / "signals.json").write_text(json.dumps(state, allow_nan=False) + "\n")
