"""前日までの買い目で補正を学び、翌日の候補を旧方式と同じレースで比較する。"""
import datetime as dt
import json
from bisect import bisect_right
from collections import Counter
from copy import copy
from dataclasses import dataclass, field

from . import accuracy, monitor, portfolios, review, timing_study
from .adaptive import Replay
from .returns import MIN_EV, MIN_HITS, bucket

WINDOW = 30
MIN_DAYS = 14
MIN_POINTS = 1000
MAX_PICKS = 3


def probability_band(bt, p):
    return bt, bisect_right((.02, .05, .1, .2, .4), p)


def market_band(bt, odds, minutes):
    return bt, bisect_right((10, 30, 100), odds), bisect_right((5, 10), minutes)


@dataclass
class Sample:
    expected: Counter = field(default_factory=Counter)
    hits: Counter = field(default_factory=Counter)
    ev_hits: Counter = field(default_factory=Counter)
    market_hits: Counter = field(default_factory=Counter)
    quoted: Counter = field(default_factory=Counter)
    paid: Counter = field(default_factory=Counter)
    ratios: Counter = field(default_factory=Counter)

    def learn(self, race):
        minutes = race.get("odds_min")
        if minutes is not None and minutes < 0:
            return
        for bt, items in race["vp"].items():
            for _, p, odds, ev, yen, hit in items:
                if not hit and yen:  # 返還・特払い
                    continue
                prob = probability_band(bt, p)
                self.expected[prob] += p
                self.hits[prob] += hit
                if not hit or odds <= 0:
                    continue
                key = bucket(bt, ev)
                self.ev_hits[key] += 1
                self.quoted[key] += 100 * odds
                self.paid[key] += yen
                if minutes is not None:
                    market = market_band(bt, odds, minutes)
                    self.market_hits[market] += 1
                    self.ratios[market] += min(1.5, yen / (100 * odds))

    def combine(self, other):
        for name in vars(self):
            getattr(self, name).update(getattr(other, name))

    def rates(self):
        return {k: min(1., self.paid[k] / q) for k, q in self.quoted.items()
                if self.ev_hits[k] >= MIN_HITS}

    def adjust(self, bt, item, rate, minutes):
        p, odds = item["p"], item["odds"]
        key = probability_band(bt, p)
        # 期待的中10件分を元の予測に寄せ、少数の的中で上方修正しない。
        multiplier = min(1., (self.hits[key] + 10) / (self.expected[key] + 10))
        market = market_band(bt, odds, minutes)
        # 時間帯・オッズ帯の観測が少ない時は従来の下落率に寄せる。
        discount = min(1., (self.ratios[market] + 10 * rate) / (self.market_hits[market] + 10))
        return p * multiplier, odds * discount

    def select(self, value, rates, minutes, scores=None):
        ranked = []
        for bt, items in value.items():
            for item in items:
                rate = rates.get(bucket(bt, item["ev"]))
                if rate is None:
                    continue
                p, odds = self.adjust(bt, item, rate, minutes)
                if scores is not None:
                    scores[bt, item["combo"]] = (p, odds, item["odds"] * rate)
                ev = p * odds
                if ev >= MIN_EV and self.expected[probability_band(bt, item["p"])] >= 5:
                    ranked.append((bt, dict(item, adjusted_p=round(p, 5),
                                            adjusted_odds=round(odds, 2), ev=round(ev, 3))))
        selected = {bt: [] for bt in value}
        for bt, item in sorted(ranked, key=lambda pair: -pair[1]["ev"])[:MAX_PICKS]:
            selected[bt].append(item)
        return selected


def approved(days, old, new, errors):
    return (days >= MIN_DAYS and min(old["points"], new["points"]) >= MIN_POINTS
            and new["roi"] > max(100, old["roi"]) and new["profit"] > old["profit"]
            and new["stress_roi"] > max(100, old["stress_roi"])
            and errors["wins"] >= 30 and errors["new_brier"] < errors["old_brier"]
            and errors["new_mae"] < errors["old_mae"])


def validate(history, date):
    end = dt.date.fromisoformat(date)
    window = dt.timedelta(days=WINDOW)
    start = end - 3 * window  # 評価期間・選別の学習期間・初期の倍率補正
    days = {}
    observed = {}
    historical = review.archive()
    timings = {}
    studies = {}
    backfill = timing_study.archive()
    published = {}
    for path in sorted(history.glob("????-??.json")):
        if start.isoformat()[:7] <= path.stem <= date[:7]:
            for day, data in json.loads(path.read_text())["days"].items():
                if start.isoformat() <= day < date:
                    key = dt.date.fromisoformat(day)
                    observed[key] = data.get("list", [])
                    if key >= end-window:
                        if "timing_study_v1" in data:
                            studies[day] = data["timing_study_v1"]
                        elif day in backfill and backfill[day]["head"] == data.get("audit_head"):
                            studies[day] = backfill[day]["study"]
                        if data.get("accuracy_v1"):
                            published[key] = data["accuracy_v1"]
                        archived = historical["days"].get(day)
                        if archived or data.get("timing"):
                            timings[day] = archived or data["timing"]
                        deadlines = historical["deadlines"].get(day, {})
                        for r in observed[key]:
                            if not r.get("deadline"):
                                r["deadline"] = deadlines.get(f'{r.get("j")}-{r.get("r")}')
                    days[key] = [r for r in observed[key] if "vp" in r]
    replay = Replay()
    summaries = {}
    for day in sorted(days) + [end]:
        sample = Sample()
        for past, summary in summaries.items():
            if past >= day - window:
                sample.combine(summary)
        policy = replay.policy(sample, day - window)
        if day == end:
            sample = copy(sample)  # policy が参照する集計にはリンクを持たせない
            sample.policy = policy
            break
        replay.evaluate(day, days[day], policy, day >= end - window)
        summaries[day] = Sample()
        for race in days[day]:
            summaries[day].learn(race)
    errors = replay.calibrated_errors
    current = replay.results["base"].summary()
    candidate = replay.results["calibrated"].summary()
    report = dict(as_of=date, days=replay.days, races=replay.races, current=current, candidate=candidate,
                  min_days=MIN_DAYS, min_points=MIN_POINTS,
                  active=approved(replay.days, current, candidate, errors))
    for key, denominator in (("brier", "tickets"), ("mae", "wins")):
        n = errors[denominator]
        report[key] = {name: errors[name + "_" + key] / n if n else None for name in ("old", "new")}
        report[key]["n"] = n
    report["adaptive"] = replay.report(policy, approved)
    report["stability"] = monitor.summary(replay.diagnostics.rows["adaptive"])
    report["diagnostics"] = replay.diagnostics.report()
    if timings:
        report["timing"] = dict(days=len(timings), restored=len(set(timings) & historical["days"].keys()),
                                modes=review.timing_report(timings), errors=review.price_report(timings))
    forward = portfolios.Comparison()
    for day, races in observed.items():
        if day >= end - window:
            for r in races:
                if r.get("portfolios_v1"):
                    forward.add(day, r, r["portfolios_v1"], r.get("study_v1"))
    report["portfolios"] = dict(replay=replay.portfolios.report(), published=forward.report())
    report["study"] = dict(replay=replay.portfolios.study.report(), published=forward.study.report(),
                           quinella_cut=policy.quinella_cut)
    report["accuracy"] = dict(coef=policy.correction, enabled=policy.enabled,
                              replay=accuracy.windows(replay.accuracy, end),
                              published=accuracy.windows(published, end),
                              confidence=accuracy.confidence(observed, end))
    report["execution"] = timing_study.report(timings, observed, studies, end)
    monitor.guard(observed, end, report)
    return sample, report


if __name__ == "__main__":
    import argparse

    from .config import DATA

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("date", type=dt.date.fromisoformat, help="判定日（この日以降は使わない）")
    args = parser.parse_args()
    _, report = validate(DATA / "history", args.date.isoformat())
    print(json.dumps(report, indent=2, allow_nan=False, ensure_ascii=False))
