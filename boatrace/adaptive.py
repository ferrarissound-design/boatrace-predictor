"""券種別の補正・選別。予測時のパラメータと、当日の採点結果を分離する。"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from heapq import nlargest
from math import log

import numpy as np

from . import accuracy, calibration, portfolios, review, safety
from .returns import bucket, return_picks

CUTS = (1.10, 1.25, 1.50, 2.00)
MIN_SUPPORT = 30


def features(p, odds, minutes):
    return (1., log(max(1., odds))/4, min(minutes, 20)/10, min(p*odds, 5)/2)


class Closing:
    """的中時の確定倍率 / 取得倍率をリッジ回帰。日ごとの十分統計量を蓄積。"""
    def __init__(self):
        self.xx = defaultdict(lambda: np.zeros((4, 4)))
        self.xy = defaultdict(lambda: np.zeros(4))

    def learn(self, bt, p, odds, minutes, yen):
        x = np.array(features(p, odds, minutes))
        self.xx[bt] += np.outer(x, x)
        self.xy[bt] += x * min(1.5, yen/(100*odds))

    def merge(self, other):
        for bt in other.xx:
            self.xx[bt] += other.xx[bt]
            self.xy[bt] += other.xy[bt]

    def fit(self):
        return {bt: np.linalg.solve(xx + 5*np.eye(4), self.xy[bt]+[5, 0, 0, 0]).tolist()
                for bt, xx in self.xx.items() if xx[0, 0] >= MIN_SUPPORT}


@dataclass
class Results:
    races: int = 0
    points: int = 0
    paid: int = 0
    skip: int = 0
    largest: list = field(default_factory=list)

    def add(self, amounts):
        self.races += 1
        self.skip += not amounts
        self.points += len(amounts)
        self.paid += sum(amounts)
        self.largest = nlargest(3, self.largest + amounts)

    def merge(self, other):
        self.races += other.races
        self.points += other.points
        self.paid += other.paid
        self.skip += other.skip
        self.largest = nlargest(3, self.largest + other.largest)

    def summary(self):
        n = self.points
        def roi(k):
            return (self.paid - sum(self.largest[:k])) / n if n else None
        return dict(points=n, skip=self.skip, yen=self.paid, profit=self.paid - 100*n,
                    roi=roi(0), stress_roi=roi(1), top3_roi=roi(3))


class Feedback:
    """過去の各日に、その日より前の情報で予測できた候補だけで学ぶ。"""
    def __init__(self):
        self.closing = Closing()
        self.training = calibration.Training()
        self.loss = defaultdict(Counter)
        self.cuts = defaultdict(Results)
        self.groups = defaultdict(Results)

    def merge(self, other):
        self.closing.merge(other.closing)
        self.training.merge(other.training)
        for bt, loss in other.loss.items():
            self.loss[bt].update(loss)
        for k, value in other.cuts.items():
            self.cuts[k].merge(value)
        for k, value in other.groups.items():
            self.groups[k].merge(value)

    def settings(self, bt):
        loss = self.loss[bt]
        # 元の確率と補正確率を混合。過去の二乗誤差を最小化し、少数時は等分へ寄せる。
        w = (loss["cross"] + .125) / (loss["square"] + .25)
        # 払戻倍率は絶対誤差の小さいモデルを優先。10的中分は等分とする。
        z = (loss["base"] + 5) / (loss["base"] + loss["market"] + 10)
        scores = {}
        for cut in CUTS:
            r = self.cuts[bt, cut]
            if r.points >= MIN_SUPPORT:
                scores[cut] = (r.paid - r.largest[0] - 100*r.points) / (r.points + 100)
        threshold = max(scores, key=scores.get) if scores else CUTS[0]
        return dict(p_weight=max(0., min(1., w)), odds_weight=z, threshold=threshold,
                    support=self.cuts[bt, threshold].points)


class Policy:
    def __init__(self, sample, feedback):
        self.coef = feedback.closing.fit()
        self.correction = feedback.training.fit()
        self.enabled = feedback.training.enabled()
        self.sample = sample
        self.rates = sample.rates()
        self.settings = {bt: feedback.settings(bt) for bt in sorted({k[0] for k in self.rates})}
        # 比較専用。過去の最大払戻を引いても原価を超える最も低い下限。
        minimum = self.settings.get("quinella", {}).get("threshold")
        self.quinella_cut = None
        if minimum is not None:
            for cut in CUTS:
                history = feedback.cuts["quinella", cut]
                if cut >= minimum and history.points >= MIN_SUPPORT and history.summary()["stress_roi"] > 100:
                    self.quinella_cut = cut
                    break
        # 上位候補の平均払戻が原価を割った時間帯・期待値帯。
        self.avoid = {k for k, r in feedback.groups.items()
                      if r.races >= MIN_SUPPORT and r.paid < 100*r.points}

    def select(self, value, minutes, audit=None):
        ranked = []
        for bt, items in value.items():
            for item in items:
                rate = self.rates.get(bucket(bt, item["ev"]))
                if rate is None:
                    continue
                cfg = self.settings[bt]
                p, o = item["p"], item["odds"]
                calibrated, market = self.sample.adjust(bt, item, rate, minutes)
                if bt in self.coef:
                    ratio = sum(a*b for a, b in zip(self.coef[bt], features(p, o, minutes)))
                    market = max(1., o * min(1., ratio))
                base = o * rate
                prob = p + cfg["p_weight"] * (calibrated - p)
                odds = max(1., base + cfg["odds_weight"] * (market - base))
                if audit is not None:
                    audit[bt, item["combo"]] = (p, calibrated, prob, base, market, odds)
                ev = prob * odds
                if ev >= CUTS[0]:
                    ranked.append((bt, dict(item, adjusted_p=round(prob, 5),
                                            adjusted_odds=round(odds, 2), ev=round(ev, 3))))
        ranked.sort(key=lambda pair: (-pair[1]["ev"], pair[0], pair[1]["combo"]))
        group = (minutes >= 5, ranked[0][1]["ev"] >= 1.5) if ranked else None
        picks = {bt: [] for bt in value}
        for bt, x in self.eligible(ranked, group)[:3]:
            picks[bt].append(x)
        return picks, ranked, group

    def eligible(self, ranked, group):
        if group in self.avoid:
            return []
        return [(bt, x) for bt, x in ranked if x["ev"] >= self.settings[bt]["threshold"]]


def record_errors(errors, p, prob, base, odds, hit, yen):
    errors["tickets"] += 1
    errors["old_brier"] += (p-hit)**2
    errors["new_brier"] += (prob-hit)**2
    if hit:
        errors["wins"] += 1
        errors["old_mae"] += abs(base-yen/100)
        errors["new_mae"] += abs(odds-yen/100)


class Replay:
    def __init__(self):
        self.past = {}
        self.accuracy = {}
        self.diagnostics = review.Diagnostics()
        self.portfolios = portfolios.Comparison()
        self.errors = Counter()
        self.calibrated_errors = Counter()
        self.results = {k: Results() for k in ("base", "calibrated", "adaptive")}
        self.by_type = defaultdict(Results)
        self.days = self.races = self.blocked = 0

    def policy(self, sample, start):
        feedback = Feedback()
        for day, daily in self.past.items():
            if day >= start:
                feedback.merge(daily)
        return Policy(sample, feedback)

    def evaluate(self, day, races, policy, score):
        daily = Feedback()
        before = self.races
        for race in races:
            minutes = race.get("odds_min")
            if minutes is None or minutes < 0:
                continue
            value = {bt: [dict(combo=c, p=p, odds=o, ev=e) for c, p, o, e, _, _ in items]
                     for bt, items in race["vp"].items()}
            audit = {}
            picks, ranked, group = policy.select(value, minutes, audit)
            amounts = {}
            excluded = set()
            for bt, items in race["vp"].items():
                for c, raw_p, raw_o, _, yen, hit in items:
                    daily.training.learn(bt, raw_p, raw_o, yen, hit)
                    if hit and raw_o > 0:
                        daily.closing.learn(bt, raw_p, raw_o, minutes, yen)
                    amounts[bt, c] = yen
                    if yen and not hit:
                        excluded.add((bt, c))
                        continue
                    if (bt, c) not in audit:
                        continue
                    p, calibrated, prob, base, market, odds = audit[bt, c]
                    daily.training.evaluate(bt, p, raw_o, hit, policy.correction)
                    loss = daily.loss[bt]
                    loss["cross"] += (hit-p)*(calibrated-p)
                    loss["square"] += (calibrated-p)**2
                    if hit:
                        loss["base"] += abs(base-yen/100)
                        loss["market"] += abs(market-yen/100)
                    if score:
                        record_errors(self.errors, p, prob, base, odds, hit, yen)
            # 学習時は見送り対象も追跡し、一度除外した群でも復帰可能にする。
            for bt in value:
                candidates = [x for name, x in ranked if name == bt][:3]
                candidates = [x for x in candidates if (bt, x["combo"]) not in excluded]
                for cut in CUTS:
                    daily.cuts[bt, cut].add([amounts[bt, x["combo"]] for x in candidates if x["ev"] >= cut])
            group_paid = [amounts[bt, x["combo"]] for bt, x in ranked[:3]
                          if (bt, x["combo"]) not in excluded]
            if group_paid:
                daily.groups[group].add(group_paid)
            if not score or not policy.rates:
                continue
            check = self.accuracy.setdefault(day, {})
            trial = calibration.forecast(value, audit, policy)
            accuracy.measure(check, trial, race["vp"])
            tri = race["vp"].get("trifecta", [])
            if tri and not any(y and not hit for *_, y, hit in tri):
                accuracy.order_result(check, "value", [x[0] for x in tri], race.get("o"), sum(x[4] for x in tri))
            scores = {}
            calibrated = policy.sample.select(value, policy.rates, minutes, scores)
            for bt, items in race["vp"].items():
                for c, p, _, _, yen, hit in items:
                    if (bt, c) in scores and (hit or not yen):
                        prob, odds, base = scores[bt, c]
                        record_errors(self.calibrated_errors, p, prob, base, odds, hit, yen)
            self.races += 1
            self.blocked += group in policy.avoid
            methods = dict(base=return_picks(value, policy.rates), calibrated=calibrated, adaptive=picks)
            self.diagnostics.observe(day, race, methods, amounts, excluded, ranked, group, policy)
            eligible = policy.eligible(ranked, group)
            choices = portfolios.variants(methods["base"], eligible)
            check = safety.screen(eligible, policy.quinella_cut)
            detail = safety.differences(choices, check, amounts)
            self.portfolios.add(day, race, portfolios.score(choices, amounts, excluded), detail)
            for name, selected in methods.items():
                self.results[name].add([amounts[k] for k in review.tickets(selected)])
            for bt in sorted(policy.settings.keys() | self.by_type.keys() | picks.keys()):
                if bt not in self.by_type:
                    self.by_type[bt] = Results(skip=self.races-1, races=self.races-1)
                self.by_type[bt].add([amounts[bt, x["combo"]] for x in picks.get(bt, [])])
        self.days += self.races > before
        self.past[day] = daily

    def report(self, policy, approved):
        rows = {k: r.summary() for k, r in self.results.items()}
        new = rows["adaptive"]
        active = all(approved(self.days, rows[k], new, self.errors) for k in ("base", "calibrated"))
        active = active and new["top3_roi"] > max(100, rows["base"]["top3_roi"], rows["calibrated"]["top3_roi"])
        out = dict(days=self.days, races=self.races, blocked=self.blocked, settings=policy.settings, regression=sorted(policy.coef),
                   active=active, by_type={k: r.summary() for k, r in self.by_type.items()}, **rows)
        for metric, key in (("mae", "wins"), ("brier", "tickets")):
            n = self.errors[key]
            out[metric] = dict(n=n, **{k: self.errors[k+"_"+metric]/n if n else None for k in ("old","new")})
        return out
