"""締切前の選択を固定した比較。分析用の結果は買い目の採用には使わない。"""
from collections import Counter, defaultdict

from .config import VENUES

BUDGET = 600
RACE_CAP = 10
ALTERNATIVES = ("diverse", "variable", "screen")


def screen(eligible, cut):
    """券種別上位3点のうち2連複だけに追加の下限を適用。補充しない。"""
    return [[x["combo"], x["ev"], cut is not None and x["ev"] >= cut]
            for bt, x in eligible[:3] if bt == "quinella"]


def differences(choices, quinella, amounts):
    """当時の選択から差分だけを精算。JSONから読み戻した組も扱う。"""
    base = set(map(tuple, choices["adaptive"]))
    drop = {("quinella", c) for c, _, keep in quinella if not keep}

    def items(keys):
        return [[bt, c, amounts[bt, c]] for bt, c in sorted(keys)]

    changes = {}
    for name in ALTERNATIVES:
        new = base - drop if name == "screen" else set(map(tuple, choices[name]))
        if new != base:
            changes[name] = [items(base - new), items(new - base)]
    return dict(changes=changes, quinella=[[ev, keep, amounts["quinella", c]] for c, ev, keep in quinella])


class EqualBudget:
    """全方式が1点以上選んだ共通レースで、同額を点数で均等割りする。"""
    def __init__(self, methods):
        self.methods = methods
        self.days = Counter()
        self.payouts = defaultdict(list)

    def add(self, day, scores):
        if not all(scores[k][0] for k in self.methods):
            return
        self.days[str(day)] += 1
        for name in self.methods:
            n, paid = scores[name][:2]
            self.payouts[name].append(paid / n)  # 100円あたりの払戻

    def report(self):
        count = sum(self.days.values())
        methods = {}
        for name, payouts in self.payouts.items():
            total = sum(payouts)
            methods[name] = dict(roi=round(total/count, 2),
                                 net=round((total/100-count)*BUDGET),
                                 capped=round(sum(min(p, RACE_CAP*100) for p in payouts)/count, 2),
                                 stress=round((total-max(payouts))/count, 2))
        return dict(races=count, days=len(self.days), budget=BUDGET, cap=RACE_CAP, methods=methods)


def accumulate(table, label, yen):
    entry = table.setdefault(label, [0, 0])
    entry[0] += 1
    entry[1] += yen


class Study:
    def __init__(self, methods):
        self.equal = EqualBudget(methods)
        self.races = self.detailed = 0
        self.bands = {}
        self.changes = {name: dict(removed={}, added={}, better=0, worse=0, flat=0, delta=0,
                                   best=None, worst=None) for name in ALTERNATIVES}
        self.points = self.paid = 0

    def add(self, day, race, scores, detail):
        self.races += 1
        self.equal.add(day, scores)
        if detail is None:
            return
        self.detailed += 1
        n, paid = scores["adaptive"][:2]
        self.points += n
        self.paid += paid
        for ev, keep, yen in detail["quinella"]:
            band = "110〜125%未満" if ev < 1.25 else "125〜150%未満" if ev < 1.5 else "150%以上"
            accumulate(self.bands, band, yen)
            if keep:
                accumulate(self.bands, "追加条件を通過", yen)
        for name, (removed, added) in detail["changes"].items():
            row = self.changes[name]
            delta = 0
            for key, bets, sign in (("removed", removed, -1), ("added", added, 1)):
                for bt, _, yen in bets:
                    accumulate(row[key], bt, yen)
                    delta += sign * (yen-100)
            row["delta"] += delta
            row["better" if delta > 0 else "worse" if delta < 0 else "flat"] += 1
            for key, sign in (("best", 1), ("worst", -1)):
                if sign*delta > sign*(row[key] or {}).get("delta", 0):
                    row[key] = dict(day=str(day), venue=VENUES.get(race.get("j"), "不明"),
                                    race=race.get("r"), delta=delta, removed=removed, added=added)

    def report(self):
        if not self.races:
            return None
        n, yen = self.changes["screen"]["removed"].get("quinella", [0, 0])
        return dict(races=self.races, equal=self.equal.report(), detailed=self.detailed,
                    changes=self.changes, bands=self.bands, before=[self.points, self.paid],
                    after=[self.points-n, self.paid-yen])


def drift(trials, end, name):
    """直近3日とその前の27日で、同じ方式の候補ごとの平均二乗誤差を比較する。"""
    groups = defaultdict(lambda: [[0, 0, 0.], [0, 0, 0.]])
    for day, race in trials:
        _, _, loss, count, _ = race["published_trial"][name]
        if not count:
            continue
        labels = []
        if race.get("j") in VENUES:
            labels.append(VENUES[race["j"]])
        if race.get("deadline"):
            time = race["deadline"].zfill(5)
            labels.append("12時前" if time < "12:00" else "12〜17時未満" if time < "17:00" else "17時以降")
        for label in labels:
            group = groups[label][int((end-day).days <= 3)]
            group[0] += 1
            group[1] += count
            group[2] += loss

    alerts = []
    checked = 0
    for label, pair in sorted(groups.items()):
        if any(races < 10 or count < 100 for races, count, _ in pair):
            continue
        checked += 1
        old, recent = [loss/count for _, count, loss in pair]
        if recent-old >= .005 and recent >= old*1.25:
            alerts.append(dict(label=label, old=old, recent=recent, counts=[p[1] for p in pair]))
    return dict(checked=checked, alerts=alerts)
