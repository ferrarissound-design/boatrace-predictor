"""朝と直前の1着予想を1対3で合成し、通常の買い目とは独立して検証する。"""
import json
from math import log

from . import publication
from .config import DATA

LANES = tuple("123456")


def distribution(p):
    """表示用に丸めた6艇の1着確率を正規化する。"""
    if not p or len(p) != 6 or not all(isinstance(x, (float, int)) and 0 < x < 1 for x in p):
        return None
    total = sum(p)
    if abs(total - 1) > .001:
        return None
    return [x / total for x in p]


def blend(pre, live):
    a, b = distribution(pre), distribution(live)
    if not a or not b:
        return None
    return [round((x + 3*y)/4, 8) for x, y in zip(a, b)]


def forecast(pre, live, boats, exhibition):
    """朝と同じ6選手が同じ枠で出走することを確認できた時だけ作る。"""
    if len(boats) != 6 or {b["waku"] for b in boats} != set(range(1, 7)):
        return None
    for b in boats:
        seen = exhibition.get(b["waku"], {})
        if (b.get("sub") or b.get("scratched") or not seen.get("toban")
                or seen["toban"] != b["toban"] or not seen.get("exhibition")):
            return None
    return blend(pre, live)


def observe(out, version, winner, payout):
    """公開版の単勝1点と合成案を同じレースで採点。合成案は保存した値だけ使う。"""
    if version.get("hold") or not version.get("win_blend_v1") or winner not in range(1, 7):
        return
    probs = {name: distribution(version.get(key))
             for name, key in (("pre", "pre_p"), ("live", "live_p"), ("blend", "win_blend_v1"))}
    if not all(probs.values()):
        return
    choices = {}
    for name in ("pre", "live"):
        picks = (version.get(name) or {}).get("win")
        if not picks or len(picks) != 1 or picks[0] not in LANES:
            return
        choices[name] = int(picks[0])
    p = probs["blend"]
    choices["blend"] = p.index(max(p)) + 1
    out["n"] = out.get("n", 0) + 1
    for name, choice in choices.items():
        row = out.setdefault(name, dict(hits=0, loss=0., yen=0))
        row["loss"] -= log(probs[name][winner-1])
        if choice == winner:
            row["hits"] += 1
            row["yen"] += payout
    out["changed"] = out.get("changed", 0) + int(choices["live"] != choices["blend"])
    for name, other in (("live", "blend"), ("blend", "live")):
        key = name + "_only"
        out[key] = out.get(key, 0) + int(choices[name] == winner != choices[other])


def score(out, version, pay, refunds):
    winners = pay.get("win") or []
    if refunds or len(winners) != 1 or "特払" in (pay.get("win_note") or ""):
        return
    item = winners[0]
    if item["combo"] in LANES and item["yen"] > 0:
        observe(out, version, int(item["combo"]), item["yen"])


def replay(data=DATA):
    """探索用。既存の公開版から再計算する。過去の選手交代・返還・払戻は再現しない。"""
    days = {}
    for path in sorted((data / "history").glob("????-??.json")):
        for date, day in sorted(json.loads(path.read_text())["days"].items()):
            if not day.get("audit_head") or not (data / "audit" / f"{date}.jsonl").exists():
                continue
            batch = dict(date=date, audit_head=day["audit_head"],
                         races=[dict(jcd=r["j"], rno=r["r"], deadline=r.get("deadline"))
                                for r in day["list"]])
            releases = publication.published(data, batch)
            result = {}
            for r in day["list"]:
                release = releases.get((r["j"], r["r"]))
                if not release or not r.get("o") or r.get("h"):
                    continue
                version = release[2]
                trial = blend(version.get("pre_p"), version.get("live_p"))
                observe(result, dict(version, win_blend_v1=trial), int(r["o"].split("-")[0]), 0)
            if result:
                days[date] = result
    return days


if __name__ == "__main__":
    days = replay()
    for date, row in days.items():
        print(date, row["n"], "R", *(row[k]["hits"] for k in ("pre", "live", "blend")))
    n = sum(r["n"] for r in days.values())
    if n:
        for name in ("pre", "live", "blend"):
            hits = sum(r[name]["hits"] for r in days.values())
            loss = sum(r[name]["loss"] for r in days.values())
            print(f"{name} {hits}/{n} 的中率 {hits/n:.2%} 対数損失 {loss/n:.6f}")
        for key in ("changed", "live_only", "blend_only"):
            print(key, sum(r[key] for r in days.values()))
