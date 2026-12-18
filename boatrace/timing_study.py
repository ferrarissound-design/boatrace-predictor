"""回収率重視の公開時刻・見送り・倍率急落の診断。実際の買い目には反映しない。"""
import datetime as dt
import json
from collections import Counter, defaultdict
from pathlib import Path

from . import audit, review
from .model import settle, winning_payout

# この日までの結果は探索済み。新しい版で事前記録できた日だけ別集計。
CUTOFF = "2026-12-18"
KEYS = ("5", "3", "1", "0")


def add(rows, key, races, points, yen):
    row = rows.setdefault(key, [0, 0, 0])
    row[0] += races
    row[1] += points
    row[2] += yen


def total(items):
    return sum(x[0] for x in items.values()), sum(x[1] for x in items.values())


def available(r):
    return not r.get("hold") and isinstance(r.get("return_picks"), dict)


def tickets(r):
    return {(bt, x["combo"]): x["odds"] for bt, items in r["return_picks"].items() for x in items}


def early_prices(study, before, last, trail, outcome):
    """5分前に選んだ組を追跡。2回目の観測がない組を横ばいに数えない。"""
    if not before.get("odds_at") or not last.get("odds_at"):
        return
    if dt.datetime.fromisoformat(before["odds_at"]) >= dt.datetime.fromisoformat(last["odds_at"]):
        return
    final = {(bt, x["combo"]): x["odds"] for bt, items in (last.get("value_picks") or {}).items()
             for x in items}
    # 同じ取得時刻の保存表なら、候補から外れた組も比較できる。
    for point in trail:
        if point["at"] == last["odds_at"]:
            final.update({(bt, c): o for bt, quotes in point["quotes"].items() for c, o in quotes.items()})
    for (bt, c), price in tickets(before).items():
        if bt == "place":  # 複勝の下限オッズは比較しない
            continue
        result = outcome(bt, c)
        new = final.get((bt, c))
        if not price or not new or result is None:
            study["unknown"] = study.get("unknown", 0)+1
            continue
        yen, hit = result
        if yen and not hit:
            continue
        label = "drop" if new <= .8*price else "other"
        row = study.setdefault(label, [0, 0, 0, 0, 0])
        row[0] += 1
        row[1] += yen
        if hit:
            row[2] += 1
            row[3] += round(100*price)
            row[4] += round(100*new)


def observe(study, date, timing, record, trail, pay=None, refunds=None):
    k = record["j"], record["r"]
    versions = timing.snapshots.get(k, {})
    shown = record.get("published", {})
    if not shown.get("return") or shown.get("hold") or 0 not in versions or k not in timing.first:
        return
    last = versions[0][1]
    if not available(last):
        return
    points, yen = total(shown["return"])
    stamp, first = timing.first[k]
    boundary = audit.deadline(date, first["deadline"]) - dt.timedelta(minutes=5)
    at = first.get("odds_at")
    if stamp <= boundary:
        label = "early"
    elif not at:
        label = "unknown"
    elif dt.datetime.fromisoformat(at) <= boundary:
        label = "delivery"
    else:
        label = "acquisition"
    add(study.setdefault("first", {}), label, 1, points, yen)
    if not all(m in versions and available(versions[m][1]) for m in review.MINUTES):
        return
    before = versions[5][1]
    changed = tickets(before).keys() != tickets(last).keys()
    group = "changed" if changed else "same"
    add(study.setdefault("updates", {}), group, 1, points, yen)
    if before.get("odds_at") and last.get("odds_at") and before["odds_at"] != last["odds_at"]:
        study["refreshed"] = study.get("refreshed", 0)+1
    if pay is None:
        # 復元時は過去の照合結果が残る組だけ。未知の払戻を0円としない。
        saved = {(bt, c):(y, h) for bt, items in record.get("vp", {}).items() for c, _, _, _, y, h in items}
        def outcome(bt, c):
            return saved.get((bt, c))
    else:
        def outcome(bt, c):
            return settle(bt, c, pay, refunds), winning_payout(bt, c, pay) > 0
    early_prices(study, before, last, trail, outcome)
    if date <= CUTOFF or pay is None:
        return
    # 4時点で同じ比較ルールを締切前に保存したレースに限定する。
    locked = {(versions[m][1].get("trial") or {}).get("timing_v1") for m in review.MINUTES}
    if len(locked) != 1 or not locked.issubset(KEYS):
        return
    chosen = locked.pop()
    holdout = study.setdefault("holdout", {})
    for name, minute in (("choice",chosen), ("final","0"), ("five","5")):
        bets = tickets(versions[int(minute)][1])
        add(holdout, name, 1, len(bets), sum(settle(bt, c, pay, refunds) for bt, c in bets))


def describe(rows):
    r, n, y = [sum(part) for part in zip(*rows)] if rows else (0, 0, 0)
    worst = min(((y-b)/(n-a) for _, a, b in rows if a and n > a), default=None)
    return dict(days=sum(a > 0 for _, a, _ in rows), races=r, points=n, net=y-100*n,
                roi=y/n if n else None, worst=worst)


def selection(timings):
    # 同じレースで1日ずつ除いた最低回収率が最大の時点。未達・同率は最終を優先。
    scores = {key: describe([day["paired"]["return"][key] for day in timings.values()])
              for key in reversed(KEYS)}
    if not all(t["days"] >= 5 and t["points"] >= 100 for t in scores.values()):
        return "0", False, scores
    return max(scores, key=lambda k: scores[k]["worst"]), True, scores


def archive():
    return json.loads(Path(__file__).with_name("timing_archive.json").read_text())


def report(timings, observed, studies, end):
    current = {d: s for d, s in timings.items() if 0 < (end-dt.date.fromisoformat(d)).days <= 30}
    chosen, ready, scores = selection(current)
    groups = defaultdict(list)
    records = []
    detail_dates = []
    for date, day in sorted(current.items()):
        paired = day["paired"]["return"]
        full = paired["0"]
        other = [n-v for n, v in zip(day["final"]["return"], full)]
        if full[0] or other[0]:
            records.append(dict(date=date, full=full, other=other))
            groups["full"].append(full)
            groups["other"].append(other)
            groups["final"].append(day["final"]["return"])
        per_day = {}
        for r in observed.get(dt.date.fromisoformat(date), []):
            pub = r.get("published") or {}
            if pub.get("hold") or not pub.get("return"):
                continue
            if total(pub["return"])[0] == 0 and pub.get("value"):
                n, y = total(pub["value"])
                add(per_day, "skipped" if n else "empty", 1, n, y)
        for k, row in per_day.items():
            groups[k].append(row)

    drops = {"drop": [0]*5, "other": [0]*5}
    count = Counter()
    for date, day in sorted(current.items()):
        study = studies.get(date)
        if not study:
            continue
        if study.get("first"):
            detail_dates.append(date)
        for group in ("first", "updates", "holdout"):
            for k, row in study.get(group, {}).items():
                groups[group+"_"+k].append(row)
        if study.get("updates"):
            # 同一買い目の払戻は5分前も最終も一致する。差し引くと変更分だけが残る。
            same = study["updates"].get("same", [0,0,0])
            cohort = day["paired"]["return"]
            after = study["updates"].get("changed", [0, 0, 0])
            if [x+y for x, y in zip(after, same)] == cohort["0"]:
                groups["changed_before"].append([x-y for x, y in zip(cohort["5"], same)])
        for k in drops:
            drops[k] = [x+y for x, y in zip(drops[k],study.get(k,[0]*5))]
        count.update({k:study.get(k,0) for k in ("unknown","refreshed")})
    return dict(days=records, detail_dates=detail_dates, groups={k: describe(rows) for k, rows in groups.items()}, drops=drops,
                counts=count, selected=chosen, ready=ready, scores=scores, cutoff=CUTOFF)
