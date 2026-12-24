"""Pages の公開完了を記録し、監査ログから締切前の最終公開版を復元する。"""
import datetime as dt
import json
import math
import os

from . import audit
from .config import DATA, JST, VENUES


def load(data, day):
    path = data / "releases" / f"{day}.json"
    return json.loads(path.read_text()) if path.exists() else {}


def record(data, run, started, finished, success):
    today = json.loads((data / "today.json").read_text())
    date = today.get("target_date") or today["date"]
    records = load(data, date)
    if run in records:
        return
    head = today.get("audit_head") if not today.get("stale") and today["date"] == date else None
    # 同じオッズを後続の公開で再送しても、最初に公開できた時刻だけを使う。
    seen = {k for r in records.values() for k in r.get("quotes", {})}
    quotes = {}
    if success and head:
        for v in today.get("venues", []):
            for r in v["races"]:
                if not r.get("odds_at") or r.get("hold"):
                    continue
                key = f'{v["jcd"]}-{r["rno"]}-{r["odds_at"]}'
                if key not in seen:
                    age = (finished - dt.datetime.fromisoformat(r["odds_at"])).total_seconds()
                    if age >= 0:
                        quotes[key] = [round(age), finished < audit.deadline(date, r["deadline"])]
    records[run] = dict(head=head, ok=success, at=finished.isoformat(), quotes=quotes,
                        seconds=max(0, round((finished-started).total_seconds())))
    path = data / "releases" / f"{date}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records, separators=(",", ":")))


def stats(data, day):
    records = load(data, day)
    successes = [r for r in records.values() if r["ok"]]
    durations = [r["seconds"] for r in successes]
    quotes = [q for r in successes for q in r.get("quotes", {}).values()]
    return dict(attempts=len(records), successes=len(successes), quotes=len(quotes),
                on_time=sum(early for _, early in quotes),
                odds_delay=round(sum(age for age, _ in quotes)/len(quotes), 1) if quotes else None,
                average=round(sum(durations)/len(durations), 1) if durations else None,
                last=successes[-1]["at"] if successes else None)


def rank_info(version):
    """順位付けは締切前の公開版の買い目と一緒に保存されたランクだけを使う。"""
    phase = "live" if version.get("live") else "pre"
    grade = version.get("confidence_" + phase)
    if version.get("hold") or not version.get(phase) or grade not in ("S", "A", "B", "C"):
        return {}
    return dict(phase=phase, confidence=grade)


def backfill_ranks(data, month):
    """公開成績に朝・直前の区別とランクのみ補う。公開記録との不一致は上書きしない。"""
    changed = 0
    for date, day in month["days"].items():
        rows = day.get("list", [])
        if not any(r.get("published", {}).get("hit") for r in rows):
            continue
        batch = dict(date=date, audit_head=day["audit_head"],
                     races=[dict(jcd=r["j"], rno=r["r"], deadline=r.get("deadline")) for r in rows])
        releases = published(data, batch)
        for row in rows:
            saved = row.get("published")
            if not saved:
                continue
            key = row["j"], row["r"]
            stamp, run, version = releases[key]
            if (saved["run"] != run or saved["at"] != stamp.isoformat(timespec="seconds")
                    or saved["hold"] != version["hold"]):
                raise ValueError(f"{date} {key} 公開記録が異なります")
            info = rank_info(version)
            if not info or not saved.get("hit"):
                continue
            if any(k in saved and saved[k] != value for k, value in info.items()):
                raise ValueError(f"{date} {key} 既存のランクと一致しません")
            if not info.keys() <= saved.keys():
                saved.update(info)
                changed += 1
    return changed


def coverage(batch, releases, finished, *, issues=None):
    """結果のあるレースを、締切前の最終公開版と手元の直前予想で分類する。"""
    counts = dict(published=0, unconfirmed=0, missing=0, held=0)
    races = {(r["jcd"], r["rno"]): r for r in batch["races"] if r.get("deadline")}
    for key, race in races.items():
        if key not in finished:
            continue
        shown = releases[key][2] if key in releases else {}
        if shown.get("live") and not shown.get("hold"):
            counts["published"] += 1
            continue
        check = race.get("live_check") or {}
        if shown.get("hold") or race.get("hold"):
            code = "program" if shown.get("program_missing") or race.get("program_missing") else "held"
            counts["held"] += 1
        elif (race.get("live") and race.get("live_at") and
              dt.datetime.fromisoformat(race["live_at"]) < audit.deadline(batch["date"], race["deadline"])):
            code = "unconfirmed"
            counts["unconfirmed"] += 1
        else:
            code = check.get("code", "unknown")
            counts["missing"] += 1
        if issues is not None:
            issues.append(dict(venue=VENUES.get(key[0], str(key[0])), rno=key[1], code=code, at=check.get("at")))
    return counts


def lead(data, day):
    """直近20成功回の90パーセンタイルに、端末再取得と起動の余裕を加える。"""
    records = [r for offset in (1, 0)
               for r in load(data, (day-dt.timedelta(days=offset)).isoformat()).values() if r["ok"]]
    seconds = sorted(r["seconds"] for r in records[-20:])
    p90 = seconds[math.ceil(.9*len(seconds))-1] if seconds else 150
    return max(120, min(300, p90+45))


def published(data, batch, timing=None):
    """公開時刻は Pages アクションの成功確認後。失敗、締切同時、未記録は含めない。"""
    releases = load(data, batch["date"])
    # 前倒しが発表された場合は旧時刻で間に合っていても採点しない。
    final = {(r["jcd"], r["rno"]): r["deadline"] for r in batch.get("races", []) if r.get("deadline")}
    times = {}
    for run, r in releases.items():
        if r["ok"] and r["head"]:
            stamp = dt.datetime.fromisoformat(r["at"])
            times[r["head"]] = min(times.get(r["head"], (stamp, run)), (stamp, run))
    if not times:
        return {}
    out = {}

    def on_entry(head, latest, stored):
        if head not in times:
            return
        stamp, run = times.pop(head)
        if stamp < stored:
            raise ValueError("公開完了が予想保存より前です")
        for key, r in latest.items():
            if stamp >= audit.deadline(batch["date"], r["deadline"]):
                continue
            if key in final and final[key] != r["deadline"]:
                if stamp >= audit.deadline(batch["date"], final[key]):
                    continue
                # 公開版は書き換えず、締切何分前かの比較だけ最終時刻に合わせる。
                r = dict(r, deadline=final[key])
            if timing is not None:
                timing.observe(key, batch["date"], stamp, r)
            if key not in out or out[key][0] < stamp:
                out[key] = (stamp, run, r)

    audit.read(data / "audit", batch, on_entry)
    if times:
        raise ValueError("公開記録に対応する予想がありません")
    return out


if __name__ == "__main__":
    finished = dt.datetime.now(JST)
    started = dt.datetime.fromtimestamp(int(os.environ["DEPLOY_STARTED"]), JST)
    record(DATA, os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"],
           started, finished, os.environ["PUBLISHED"] == "true")
