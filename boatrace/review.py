"""締切時刻別の公開実績と、同日内の依存を保った回収率の診断。採用判定には使わない。"""
from collections import Counter, defaultdict
import datetime as dt
import json
from pathlib import Path

import numpy as np

from . import audit, monitor
from .model import settle, winning_payout

MINUTES = (5, 3, 1, 0)
MODES = ("hit", "value", "return")


def archive():
    return json.loads(Path(__file__).with_name("recovered.json").read_text())


def interval(daily, decimals=1):
    """日を単位に復元抽出し、合計値÷合計件数で区間を求める。decimals=None なら丸めない。"""
    if len(daily) < 5 or sum(n > 0 for n, _ in daily.values()) < 5:
        return None
    # 追記・再集計の順番によらず、同じ乱数で同じ日を引く。
    a = np.array([daily[d] for d in sorted(daily)], dtype=float)
    indices = np.random.default_rng(37).integers(len(a), size=(5000, len(a)))
    n, paid = a[indices].sum(axis=1).T
    bounds = np.percentile(paid[n > 0]/n[n > 0], [2.5, 97.5])
    return (bounds if decimals is None else bounds.round(decimals)).tolist()


def price_forecasts(audit_scores):
    """締切前の同一候補で従来と券種別の想定払戻倍率を対にする。"""
    return [[bt, combo, base, forecast]
            for (bt, combo), (_, _, _, base, _, forecast) in audit_scores.items()]


def _prices(r, sample, date):
    value = r.get("value_picks")
    if r.get("hold") or not value:
        return {}
    forecasts = (r.get("trial") or {}).get("prices")
    if forecasts is None and sample is not None and r.get("odds_at"):
        # 旧公開版に想定倍率がない場合のみ、前日までの集計で再計算。
        delta = audit.deadline(date, r["deadline"]) - dt.datetime.fromisoformat(r["odds_at"])
        if delta.total_seconds() <= 0:
            return {}
        scores = {}
        sample.policy.select(value, round(delta.total_seconds()/60, 1), scores)
        forecasts = price_forecasts(scores)
    if not forecasts:
        return {}
    raw = {(bt, x["combo"]): x["odds"] for bt, items in value.items() for x in items}
    return {(bt, c): (raw[bt, c], base, forecast) for bt, c, base, forecast in forecasts
            if (bt, c) in raw}


def price_errors(snapshots, payments, sample=None, date=None):
    """4時点すべてに存在する的中組だけを比較。返還、特払いは除く。"""
    totals = {}
    for key, versions in snapshots.items():
        if key not in payments or len(versions) != len(MINUTES):
            continue
        pay, refunds = payments[key]
        prices = {minute: _prices(r, sample, date) for minute, (_, r) in versions.items()}
        common = set.intersection(*(set(group) for group in prices.values()))
        for bt, combo in sorted(common):
            yen = winning_payout(bt, combo, pay)
            if not yen or "特払" in (pay.get(bt + "_note") or "") or any(int(c) in refunds for c in combo.split("-")):
                continue
            table = totals.setdefault(bt, {str(t): [0, 0., 0., 0.] for t in MINUTES})
            for minute, group in prices.items():
                row = table[str(minute)]
                row[0] += 1
                for i, price in enumerate(group[bt, combo], 1):
                    row[i] += abs(price - yen/100)
    return totals


def price_report(days):
    out = {}
    for day in days.values():
        for bt, by_time in day.get("price_errors", {}).items():
            for minute, row in by_time.items():
                for label in (bt, "all"):
                    total = out.setdefault(label, {}).setdefault(minute, [0, 0., 0., 0.])
                    for i, v in enumerate(row):
                        total[i] += v
    return {bt: {t: [n] + [round(e/n, 3) for e in errors] for t, (n, *errors) in table.items() if n}
            for bt, table in out.items()}


class Timing:
    """各締切の指定分前までに公開済みだった最終版を保持。保留も上書きする。"""
    def __init__(self):
        self.snapshots = defaultdict(dict)
        self.first = {}

    def observe(self, key, date, stamp, r):
        deadline = audit.deadline(date, r["deadline"])
        if stamp >= deadline:
            return
        if (not r.get("hold") and isinstance(r.get("return_picks"), dict)
                and (key not in self.first or stamp < self.first[key][0])):
            self.first[key] = stamp, r
        for minutes in MINUTES:
            if stamp > deadline - dt.timedelta(minutes=minutes):
                continue
            old = self.snapshots[key].get(minutes)
            if old is None or stamp >= old[0]:
                self.snapshots[key][minutes] = (stamp, r)

    def results(self, payments, sample=None, date=None):
        out = {m: {str(t): [0, 0, 0] for t in MINUTES} for m in MODES}
        final = {m: [0, 0, 0] for m in MODES}
        for key, versions in self.snapshots.items():
            if key not in payments:
                continue
            pay, refunds = payments[key]
            for mode in MODES:
                available = {}
                for minute, (_, r) in versions.items():
                    if r.get("hold"):
                        continue
                    bet = {"hit": r.get("live") or r.get("pre"), "value": r.get("value_picks"),
                           "return": r.get("return_picks")}[mode]
                    if isinstance(bet, dict):
                        available[minute] = bet
                buckets = [(final[mode], available[0])] if 0 in available else []
                if len(available) == len(MINUTES):
                    buckets.extend((out[mode][str(m)], bets) for m, bets in available.items())
                for bucket, bets in buckets:
                    bucket[0] += 1
                    for bt, items in bets.items():
                        for x in items:
                            c = x if isinstance(x, str) else x["combo"]
                            bucket[1] += 1
                            bucket[2] += settle(bt, c, pay, refunds)
        return dict(paired=out, final=final, price_errors=price_errors(self.snapshots, payments, sample, date))


def timing_report(days):
    out = {}
    for mode in MODES:
        paired = {}
        for minute in MINUTES:
            daily = {d: value["paired"][mode][str(minute)] for d, value in days.items()}
            n = sum(x[1] for x in daily.values())
            yen = sum(x[2] for x in daily.values())
            paired[str(minute)] = dict(races=sum(x[0] for x in daily.values()), points=n,
                                        yen=yen, roi=yen/n if n else None,
                                        ci=interval({d: x[1:] for d, x in daily.items()}))
        final = [x["final"][mode] for x in days.values()]
        races, n, yen = [sum(col) for col in zip(*final)] if final else (0, 0, 0)
        out[mode] = dict(paired=paired, covered=races, points=n, yen=yen, roi=yen/n if n else None)
    return out


def reason(bt, c, ranked, group, policy):
    if (bt, c) not in ranked:
        return "adjustment"
    if group in policy.avoid:
        return "group"
    if ranked[bt, c] < policy.settings[bt]["threshold"]:
        return "threshold"
    return "limit"


def tickets(selected):
    return [(bt, x["combo"]) for bt, items in selected.items() for x in items]


class Diagnostics:
    def __init__(self):
        self.rows = defaultdict(list)
        self.days = defaultdict(lambda: defaultdict(Counter))
        self.losses = defaultdict(Counter)
        self.concentration = defaultdict(dict)
        self.removed = defaultdict(lambda: defaultdict(Counter))

    def observe(self, day, race, methods, amounts, excluded, ranked, group, policy):
        day = str(day)
        keys = {name: tickets(value) for name, value in methods.items()}
        scores = {(bt,x["combo"]): x["ev"] for bt,x in ranked}
        for bt, c in set(keys["base"]) - set(keys["adaptive"]):
            kind = reason(bt, c, scores, group, policy)
            self.removed[day][kind].update(n=1, yen=amounts[bt,c])
        for name, picks in keys.items():
            stats = self.days[name][day]
            if not picks:
                stats.update(n=0, yen=0, races=0, hit=0)
                continue
            hit = any(amounts[k] and k not in excluded for k in picks)
            paid = sum(amounts[k] for k in picks)
            self.rows[name].append(monitor.row(day, race, len(picks), paid, hit))
            heads = [c.split("-")[0] for bt,c in picks if bt in ("win","exacta","trifecta")]
            linked = len(heads)>len(set(heads))
            if race.get("deadline"):
                self.concentration[name][self.rows[name][-1][:4]] = linked
            unique = {(bt, "-".join(sorted(c.split("-"))) if bt == "quinella" else c) for bt,c in picks}
            stats.update(races=1, n=len(picks), yen=paid, hit=int(hit),
                         multi=int(len(picks)>1), duplicates=len(picks)-len(unique),
                         linked=int(linked), linked_n=len(picks) if linked else 0, linked_yen=paid if linked else 0)
            for k in picks:
                self.losses[name][k[0]] += amounts[k]-100

    def report(self):
        out = {}
        for name, days in self.days.items():
            s = monitor.summary(self.rows[name])
            totals = Counter()
            for x in days.values():
                totals.update(x)
            worst = min(self.losses[name], key=self.losses[name].get, default=None)
            longest = []
            current = []
            for row in sorted(self.rows[name]):
                if not row[1]:
                    continue
                if row[-1]:
                    current = []
                else:
                    current.append(row)
                    if len(current) > len(longest):
                        longest = current
            span = None
            if longest:
                span = dict(start=longest[0][:2], end=longest[-1][:2],
                            net=sum(r[5]-100*r[4] for r in longest),
                            linked=sum(self.concentration[name][r[:4]] for r in longest))
            out[name] = dict(totals=totals, span=span, timed=s["timed"], misses=s["misses"], streak=s["streak"],
                             losses=self.losses[name], worst=worst if worst and self.losses[name][worst]<0 else None,
                             ci=interval({d:(x["n"],x["yen"]) for d,x in days.items()}),
                             days=dict(days))
        order = ("adjustment", "group", "threshold", "limit")
        removed = {d: {k: stats[k] for k in order if k in stats} for d, stats in self.removed.items()}
        return dict(methods=out, removed=removed)
