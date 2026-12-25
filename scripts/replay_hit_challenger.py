"""保存済みの締切前公開版から固定配分・固定点数で時系列の比較を再現する。

古いオッズアーカイブは一部候補のみなので、新しい全120組モデルを復元しない。
返還の完全な復元はできないため、この比較を新モデルの採用判定に使わない。
"""
from collections import Counter
import json
import math
from boatrace import publication, win_blend
from boatrace.config import DATA


def replay(data=DATA):
    by_day = {}
    for path in sorted((data / "history").glob("????-??.json")):
        for date, day in sorted(json.loads(path.read_text())["days"].items()):
            if not day.get("audit_head") or not (data / "audit" / f"{date}.jsonl").exists():
                continue
            batch = dict(date=date, audit_head=day["audit_head"],
                         races=[dict(jcd=r["j"], rno=r["r"], deadline=r.get("deadline"))
                                for r in day["list"]])
            releases = publication.published(data, batch)
            stats = Counter()
            for r in day["list"]:
                record = releases.get((r["j"], r["r"]))
                if not record or not r.get("o") or r.get("h") or not r.get("verified"):
                    continue
                v = record[2]
                if v.get("hold") or not v.get("pre") or not v.get("live"):
                    continue
                a, b = (win_blend.distribution(v.get(k)) for k in ("pre_p", "live_p"))
                if not a or not b or any(len(v[k].get("trifecta", [])) != 6 for k in ("pre", "live")):
                    continue
                first = r["o"][0]
                if first not in "123456":
                    continue
                live, pre = v["live"]["trifecta"], v["pre"]["trifecta"]
                p = [(x + 3*y)/4 for x, y in zip(a, b)]
                def rank(c, seq):
                    return 1/(seq.index(c)+1) if c in seq else 0
                fused = sorted(dict.fromkeys(live + pre),
                               key=lambda c: -(rank(c, live)*.75 + rank(c, pre)*.25))[:6]
                stats["n"] += 1
                stats["first_live"] += int(v["live"]["win"][0] == first)
                stats["first_blend"] += int(p.index(max(p))+1 == int(first))
                stats["loss_live"] -= math.log(b[int(first)-1])
                stats["loss_blend"] -= math.log(p[int(first)-1])
                stats["tri_live"] += int(r["o"] in live)
                stats["tri_fused"] += int(r["o"] in fused)
            if stats:
                by_day[date] = dict(stats)
    return by_day


def summarize(rows):
    ans = Counter()
    for row in rows:
        ans.update(row)
    n = ans["n"]
    if n:
        ans["loss_live"] /= n
        ans["loss_blend"] /= n
    return dict(ans)


if __name__ == "__main__":
    days = replay()
    spans = [("2026-12-15", "2026-12-20"), ("2026-12-21", "2026-12-22"),
             ("2026-12-23", "2026-12-25")]
    print(json.dumps({f"{a}..{b}":summarize(r for d,r in days.items() if a<=d<=b)
                      for a,b in spans}, ensure_ascii=False, indent=2))
