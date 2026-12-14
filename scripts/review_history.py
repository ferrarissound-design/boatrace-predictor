"""公開成功を照合できた版のみを使う。過去の予想を再生成しない。"""
import datetime as dt
import json
import subprocess
from collections import defaultdict
from pathlib import Path

from boatrace.config import WORK, JST, DATA
from boatrace.return_validation import validate
from boatrace.review import Timing, timing_report


def run():
    pay = defaultdict(dict)
    for key, item in json.loads((WORK/"checks.json").read_text()).items():
        date, j, r = key.split("/")
        pay[date][int(j), int(r)] = item
    manifest = WORK/"deploy/confirmed.json"
    if not manifest.exists():
        manifest = Path("docs/confirmed_deployments.json")
    rows = json.loads(manifest.read_text())
    times = defaultdict(Timing)
    deadlines = defaultdict(dict)
    sources = []
    for row in rows:
        at = dt.datetime.fromisoformat(row["at"]).astimezone(JST)
        if at.date().isoformat() not in pay:
            continue
        snapshot = json.loads(subprocess.check_output(["git", "show", row["commit"]+":site/data/today.json"]))
        date = snapshot["date"]
        if snapshot.get("stale") or str(at.date()) != date or not snapshot.get("venues"):
            continue
        sources.append(row)
        for v in snapshot["venues"]:
            for r in v["races"]:
                key = v["jcd"], r["rno"]
                deadlines[date][f"{key[0]}-{key[1]}"] = r["deadline"]
                times[date].observe(key, date, at, dict(pre=r.get("picks"), hold=r.get("hold"),
                    deadline=r["deadline"], odds_at=r.get("odds_at"), value_picks=r.get("value_picks"), return_picks=r.get("return_picks")))
    if len(pay) != 9 or set(pay) != set(times):
        raise ValueError("9日分の公開記録と結果が必要です")
    days = {}
    for d, timing in times.items():
        sample, _ = validate(DATA/"history", d)
        days[d] = timing.results(pay[d], sample, d)
    data = dict(days=days, deadlines=deadlines, sources=len(sources))
    Path("boatrace/recovered.json").write_text(json.dumps(data,indent=2)+"\n")
    Path("docs/confirmed_deployments.json").write_text(json.dumps(sources,indent=2)+"\n")
    print(len(sources), json.dumps(timing_report(days),indent=2))


if __name__ == "__main__":
    run()
