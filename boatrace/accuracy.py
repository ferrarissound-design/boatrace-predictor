"""前日までで固定した予想の採点。日別の合計だけを公開履歴に保存する。"""
from collections import Counter, defaultdict
from datetime import timedelta
from math import sqrt

from .model import settle
from .review import interval as day_interval


def accumulate(group, key, values):
    sums = group.setdefault(key, [0]*len(values))
    for i, x in enumerate(values):
        sums[i] += x


def stage(combos, order):
    """1着から順に候補を絞り、初めて外れた着順（0始まり）、全的中なら3。"""
    return next((i for i, n in enumerate((1, 3, 5))
                 if not any(c[:n] == order[:n] for c in combos)), 3)


def order_result(day, name, combos, order, payout):
    if not combos or not order or len(order) != 5:
        return
    where = stage(combos, order)
    accumulate(day.setdefault("orders", {}), name,
               [int(i == where) for i in range(4)] + [len(combos), payout])


def measure(day, trial, vp):
    """4方式は返還・特払い込みで精算。予測誤差には通常の勝敗だけを使う。"""
    actual = {(bt, c): (p, o, yen, hit) for bt, items in vp.items() for c, p, o, _, yen, hit in items}
    if not trial["candidates"]:
        return
    day["races"] = day.get("races", 0)+1
    for name, picks in trial["picks"].items():
        paid = [actual[bt, c][2] for bt, c in picks]
        entry = day.setdefault("methods", {}).setdefault(name, [0, 0, 0, []])
        entry[0] += len(paid)
        entry[1] += sum(paid)
        entry[2] += int(bool(paid))
        entry[3] = sorted(entry[3]+paid, reverse=True)[:3]
    for bt, c, prev, prob, price, ref, full in trial["candidates"]:
        p, odds, yen, hit = actual[bt, c]
        if yen and not hit:
            continue
        errors = [1, hit, p, prob, (p-hit)**2, (prev-hit)**2, (prob-hit)**2,
                  abs(odds-yen/100)*hit, abs(price-yen/100)*hit, (full-hit)**2, int(prob != p)]
        for key in ("all", bt):
            accumulate(day.setdefault("scores", {}), key, errors)
        band = "low" if p < .05 else "mid" if p < .2 else "high"
        accumulate(day.setdefault("bands", {}), band, [1, hit, p, prob])
        # 逆数は損益分岐点。全組の正規化済み支持率とは区別する。
        if bt != "place":
            for label, q in (("breakeven", 1/odds), ("market", ref)):
                if q:
                    key = "small" if p < 1.5*q else "middle" if p < 2*q else "large"
                    accumulate(day.setdefault(label, {}), key, [1, hit, p, prob, q, yen])


def published(day, trial, vp, pay, refunds, *, version=None):
    measure(day, trial, vp)
    winners = pay.get("trifecta") or []
    if not trial["orders"] or refunds or len(winners) != 1 or "特払" in (pay.get("trifecta_note") or ""):
        return
    if version is not None:
        # 前回の期待値候補を残しても、古いオッズ時点の比較を今回の6点と混ぜない。
        day["orders_verified"] = True
        if (not version.get("live_at") or not version.get("odds_at")
                or version["odds_at"] < version["live_at"]
                or trial["orders"].get("current") != (version.get("live") or {}).get("trifecta")):
            day["orders_skipped"] = day.get("orders_skipped", 0) + 1
            return
    for name, combos in trial["orders"].items():
        order_result(day, name, combos, winners[0]["combo"],
                     sum(settle("trifecta", c, pay, refunds) for c in combos))


def summary(days):
    totals = defaultdict(dict)
    methods = defaultdict(list)
    for day in days:
        for group in ("scores", "bands", "market", "breakeven", "orders"):
            for key, row in day.get(group, {}).items():
                # 導入前の集計では、取得時の6点と公開時の6点が同じか判定できない。
                legacy = group == "orders" and key != "value" and not day.get("orders_verified")
                accumulate(totals["legacy_orders" if legacy else group], key, row)
        for key, row in day.get("methods", {}).items():
            methods[key].append(row)
    out = dict(days=sum(bool(day.get("races")) for day in days), races=sum(day.get("races", 0) for day in days),
               scores={}, methods={}, orders=totals["orders"], legacy_orders=totals["legacy_orders"],
               orders_skipped=sum(day.get("orders_skipped", 0) for day in days))
    # 各日の同じ候補での二乗誤差の差（試験−元の予測）を組にしたまま再標本化。
    paired = {}
    for i, day in enumerate(days):
        row = day.get("scores", {}).get("all")
        if row:
            paired[i] = (row[0], row[6]-row[4])
    out["delta_interval"] = day_interval(paired, decimals=7)
    for key, (n, hits, _, _, old, prev, new, raw, price, full, changed) in totals["scores"].items():
        out["scores"][key] = dict(n=n, hits=hits, raw=old/n, prev=prev/n, new=new/n, full=full/n, changed=changed,
                                  mae=raw/hits if hits else None, adjusted=price/hits if hits else None)
    for group in ("bands", "market", "breakeven"):
        out[group] = {key: [n]+[x/n for x in rest] for key, (n, *rest) in totals[group].items()}
    for key, rows in methods.items():
        n = sum(x[0] for x in rows)
        yen = sum(x[1] for x in rows)
        top = sorted((p for x in rows for p in x[3]), reverse=True)[:3]
        without = [(yen-y)/(n-m) for m, y, _, _ in rows if m and n > m]
        out["methods"][key] = dict(points=n, net=yen-100*n, roi=yen/n if n else None,
                                   races=sum(x[2] for x in rows), stress=(yen-sum(top))/n if n else None,
                                   without_day=min(without, default=None))
    return out


def windows(source, end):
    return {str(w): summary([v for d, v in sorted(source.items()) if end-timedelta(days=w) <= d < end])
            for w in (3, 7, 30)}


def interval(n, h):
    """名目95%のWilson区間。"""
    z = 1.96
    mid = (h+z*z/2)/(n+z*z)
    half = z*sqrt(h*(1-h/n)+z*z/4)/(n+z*z)
    return [h/n, max(0., mid-half), min(1., mid+half)]


def confidence(observed, end):
    """公開版は同じ版のランクと払戻で集計。取得版は比較用として別に残す。"""
    groups = defaultdict(Counter)

    def add(source, kind, grade, row):
        if kind not in ("pre", "live") or grade not in ("S", "A", "B", "C"):
            return
        if not row or not all(row.get(k) and row[k][0] for k in ("win", "trifecta")):
            return
        groups[source, kind, grade].update(n=1, win=int(bool(row["win"][2])), tri=int(bool(row["trifecta"][2])))

    for d, races in observed.items():
        if not 0 < (end-d).days <= 30:
            continue
        for r in races:
            if not r.get("o"):
                continue
            released = r.get("published") or {}
            if released and not released.get("hold"):
                add("published", released.get("phase"), released.get("confidence"), released.get("hit"))
            if r.get("h"):
                continue
            grades = {"pre": r.get("confidence_pre")}
            grades["live" if r.get("l") else "pre"] = r.get("confidence")
            for kind, grade in grades.items():
                add("retrieved", kind, grade, r.get(kind))
    result = {"pre": {}, "live": {}, "published": {"pre": {}, "live": {}}}
    for (source, kind, grade), g in groups.items():
        n = g["n"]
        target = result["published"] if source == "published" else result
        target[kind][grade] = dict(n=n, win=interval(n, g["win"]), tri=interval(n, g["tri"]))
    return result
