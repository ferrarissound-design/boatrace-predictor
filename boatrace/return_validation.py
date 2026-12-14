"""前日までの買い目で補正を学び、翌日の候補を旧方式と同じレースで比較する。"""
import datetime as dt
import json
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field

from .returns import MIN_EV, MIN_HITS, bucket, return_picks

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


def evaluate(races, sample, current, candidate, errors):
    rates = sample.rates()
    if not rates:
        return 0
    count = 0
    for race in races:
        minutes = race.get("odds_min")
        if minutes is None or minutes < 0:
            continue
        value = {bt: [dict(combo=c, p=p, odds=o, ev=e) for c, p, o, e, _, _ in items]
                 for bt, items in race["vp"].items()}
        scores = {}
        old = return_picks(value, rates)
        new = sample.select(value, rates, minutes, scores)
        count += 1
        for bt, items in race["vp"].items():
            for combo, p, _, _, yen, hit in items:
                if (bt, combo) not in scores or (yen and not hit):
                    continue
                calibrated, forecast, original = scores[bt, combo]
                errors["tickets"] += 1
                errors["old_brier"] += (p - hit) ** 2
                errors["new_brier"] += (calibrated - hit) ** 2
                if hit:
                    errors["wins"] += 1
                    errors["old_mae"] += abs(original - yen / 100)
                    errors["new_mae"] += abs(forecast - yen / 100)
        for picks, totals in ((old, current), (new, candidate)):
            chosen = {(bt, x["combo"]) for bt, items in picks.items() for x in items}
            totals["skip"] += int(not chosen)
            totals["points"] += len(chosen)
            for bt, items in race["vp"].items():
                for c, _, _, _, yen, _ in items:
                    if (bt, c) in chosen:
                        totals["yen"] += yen
                        totals["largest"] = max(totals["largest"], yen)
    return count


def metrics(totals):
    n, yen = totals["points"], totals["yen"]
    return dict(points=n, skip=totals["skip"], yen=yen, profit=yen - 100 * n,
                roi=yen / n if n else None, stress_roi=(yen - totals["largest"]) / n if n else None)


def approved(days, old, new, errors):
    return (days >= MIN_DAYS and min(old["points"], new["points"]) >= MIN_POINTS
            and new["roi"] > max(100, old["roi"]) and new["profit"] > old["profit"]
            and new["stress_roi"] > max(100, old["stress_roi"])
            and errors["wins"] >= 30 and errors["new_brier"] < errors["old_brier"]
            and errors["new_mae"] < errors["old_mae"])


def validate(history, date):
    end = dt.date.fromisoformat(date)
    window = dt.timedelta(days=WINDOW)
    start = end - 2 * window
    days = {}
    for path in sorted(history.glob("????-??.json")):
        if start.isoformat()[:7] <= path.stem <= date[:7]:
            for day, data in json.loads(path.read_text())["days"].items():
                if start.isoformat() <= day < date:
                    days[dt.date.fromisoformat(day)] = [r for r in data.get("list", []) if "vp" in r]
    summaries = {}
    old, new, errors = Counter(), Counter(), Counter()
    evaluated = []
    races = 0
    for day in sorted(days) + [end]:
        if day >= end - window:
            sample = Sample()
            for past, summary in summaries.items():
                if past >= day - window:
                    sample.combine(summary)
            if day == end:
                break
            count = evaluate(days[day], sample, old, new, errors)
            if count:
                evaluated.append(day.isoformat())
                races += count
        summaries[day] = Sample()
        for race in days[day]:
            summaries[day].learn(race)
    current, candidate = metrics(old), metrics(new)
    report = dict(as_of=date, days=len(evaluated), races=races, current=current, candidate=candidate,
                  min_days=MIN_DAYS, min_points=MIN_POINTS,
                  active=approved(len(evaluated), current, candidate, errors))
    for key, denominator in (("brier", "tickets"), ("mae", "wins")):
        n = errors[denominator]
        report[key] = {name: errors[name + "_" + key] / n if n else None for name in ("old", "new")}
        report[key]["n"] = n
    return sample, report


if __name__ == "__main__":
    import argparse

    from .config import DATA

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("date", type=dt.date.fromisoformat, help="判定日（この日以降は使わない）")
    args = parser.parse_args()
    _, report = validate(DATA / "history", args.date.isoformat())
    print(json.dumps(report, indent=2, allow_nan=False))
