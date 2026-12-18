"""監査ログと既存の払戻照合結果だけから2026年12月15〜17日の比較表を作る。"""
import json
from pathlib import Path

from boatrace import publication, review, timing_study
from boatrace.config import DATA


def build():
    output = {}
    days = json.loads((DATA/"history/2026-12.json").read_text())["days"]
    for date in ("2026-12-15", "2026-12-16", "2026-12-17"):
        day = days[date]
        timing = review.Timing()
        releases = publication.published(DATA, dict(date=date, audit_head=day["audit_head"]), timing)
        quotes = json.loads((DATA/"odds"/(date+".json")).read_text())
        study = {}
        for rec in day["list"]:
            if not rec.get("published", {}).get("return"):
                continue
            key = rec["j"], rec["r"]
            if releases[key][1] != rec["published"]["run"]:
                raise ValueError("公開版の照合不一致")
            timing_study.observe(study, date, timing, rec, quotes.get(f"{key[0]}-{key[1]}", []))
        for field, expected in (("first",day["timing"]["final"]["return"]),
                                ("updates",day["timing"]["paired"]["return"]["0"])):
            if [sum(x) for x in zip(*study[field].values())] != expected:
                raise ValueError("過去の公開成績と一致しません")
        output[date] = dict(head=day["audit_head"], study=study)
    return output


if __name__ == "__main__":
    Path("boatrace/timing_archive.json").write_text(json.dumps(build(), indent=2)+"\n")
