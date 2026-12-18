"""回収率重視の時系列検証と、公開時に固定した比較予想による採用判定。"""
import datetime as dt
from collections import defaultdict

from .config import VENUES
from .returns import return_picks
from . import calibration, safety

METHODS = ("base", "calibrated", "adaptive")


def forecast(sample, value, minutes, res=None, odds=None):
    from . import portfolios, review

    rates = sample.policy.rates
    scores, audit = {}, {}
    calibrated = sample.select(value, rates, minutes, scores)
    adaptive, ranked, group = sample.policy.select(value, minutes, audit)
    picks = (return_picks(value, rates), calibrated, adaptive)
    eligible = sample.policy.eligible(ranked, group)
    variants = portfolios.variants(picks[0], eligible)
    return dict(version=1, portfolios_v1={k: list(map(list, v)) for k, v in variants.items()},
                quinella_v1=safety.screen(eligible, sample.policy.quinella_cut),
                prices=review.price_forecasts(audit),
                accuracy_v1=calibration.forecast(value, audit, sample.policy, res, odds),
                choices={name: [[bt, x["combo"]] for bt, xs in selected.items() for x in xs]
                                   for name, selected in zip(METHODS, picks)},
                probabilities=[[bt, c, p, round(scores[bt, c][0], 7), round(prob, 7)]
                               for (bt, c), (p, _, prob, *_) in audit.items()])


def score(trial, vp):
    outcome = {(bt, c): (yen, hit) for bt, items in vp.items() for c, _, _, _, yen, hit in items}
    result = {}
    for i, name in enumerate(METHODS):
        paid = [outcome[bt, c] for bt, c in trial["choices"][name]]
        errors = [(ps[i]-outcome[bt, c][1])**2 for bt, c, *ps in trial["probabilities"]
                  if outcome[bt, c][1] or not outcome[bt, c][0]]
        result[name] = [len(paid), sum(y for y, _ in paid), sum(errors), len(errors), any(hit for _, hit in paid)]
    return result


def summary(rows):
    groups = {name: defaultdict(lambda: [0, 0]) for name in ("date", "venue", "weekday")}
    peak = balance = drawdown = streak = longest = timed = points = yen = 0
    misses = max_misses = deficit = 0
    for day, time, j, rno, n, paid, hit in sorted(rows):
        if not n:
            continue
        points += n
        yen += paid
        for name, key in (("date", day), ("venue", VENUES.get(j, str(j))),
                          ("weekday", "月火水木金土日"[dt.date.fromisoformat(day).weekday()])):
            item = groups[name][key]
            item[0] += n
            item[1] += paid
        if not time:
            continue
        timed += 1
        net = paid - n*100
        balance += net
        deficit = max(deficit, -balance)
        misses = 0 if hit else misses + 1
        max_misses = max(max_misses, misses)
        peak = max(peak, balance)
        drawdown = max(drawdown, peak-balance)
        streak = streak+1 if net < 0 else 0
        longest = max(longest, streak)

    def worst(name):
        return min(((yen-y)/(points-n) for n, y in groups[name].values() if points > n), default=None)

    return dict(points=points, roi=yen/points if points else None, groups=groups,
                without_day=worst("date"), without_venue=worst("venue"),
                timed=timed, streak=longest, drawdown=drawdown, deficit=deficit, misses=max_misses)


def row(day, r, n, paid, hit=False):
    return (str(day), r.get("deadline") or "", r.get("j", 0), r.get("r", 0), n, paid, hit)


def guard(days, end, report):
    records = [(day, r) for day, races in days.items() if 0 < (end-day).days <= 30 for r in races]
    actual = []
    trials = []
    for day, r in records:
        if r.get("return"):
            values = list(r["return"].values())
            actual.append(row(day, r, sum(x[0] for x in values), sum(x[1] for x in values), any(x[2] for x in values)))
        if r.get("published_trial"):
            trials.append((day, r))
    report["recorded"] = summary(actual)
    report["verified"] = len(trials)
    if trials:
        report["base_drift"] = safety.drift(trials, end, "base")
    recent = [(d, r) for d, r in trials if (end-d).days <= 3]
    for name, target in (("calibrated", report), ("adaptive", report["adaptive"])):
        rows = []
        for d, r in trials:
            n, paid, _, _, hit = r["published_trial"][name]
            rows.append(row(d, r, n, paid, hit))
        stats = summary(rows)
        reasons = []
        if not target["active"]:
            reasons.append("再計算の採用条件未達")
        if len(stats["groups"]["date"]) < 7 or stats["points"] < 200:
            reasons.append("締切前の比較記録が7日・200点未満")
        if min(stats["without_day"] or 0, stats["without_venue"] or 0) <= 100:
            reasons.append("1日または1場を除いた収益性が未確認")
        count = sum(r["published_trial"][name][3] for _, r in recent)
        for key in ("base", name):
            loss = sum(r["published_trial"][key][2] for _, r in recent)
            stats[key + "_brier"] = loss/count if count else None
        if count < 100:
            reasons.append("直近3日の確率比較が100件未満")
        elif stats[name+"_brier"] > stats["base_brier"]:
            reasons.append("直近3日の確率誤差が従来方式より悪化")
        if trials:
            latest = [r["published_trial"][name] for _, r in recent]
            points = sum(x[0] for x in latest)
            recent_roi = sum(x[1] for x in latest)/points if points else None
            largest = max(row[5] for row in rows)
            robust = (sum(row[5] for row in rows)-largest)/stats["points"] if stats["points"] else None
            if points < 30:
                reasons.append("直近3日の比較予想が30点未満")
            elif recent_roi < 80:
                reasons.append("直近3日の回収率が80%未満")
            if robust is not None and robust <= 100:
                reasons.append("最多払戻の1レースを差し引くと回収率100%以下")
            stats.update(recent_points=points, recent_roi=recent_roi, robust=robust,
                         drift=safety.drift(trials, end, name))
        stats.update(reasons=reasons, count=count)
        target["forward"] = stats
        target["active"] = not reasons
    report["method"] = "adaptive" if report["adaptive"]["active"] else "calibrated" if report["active"] else "base"
