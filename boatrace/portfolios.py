"""回収率重視の比較専用。各方式は締切前の候補だけを使い、実際の買い目には触れない。"""
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import combinations, permutations
from math import sqrt

from . import monitor, review, safety

ORDERS = tuple(permutations("123456", 3))
METHODS = ("base", "adaptive", "head1", "head2", "top1", "top2", "diverse", "variable", "limited")
ODDS_CAP = 30.


@lru_cache(maxsize=512)
def outcomes(bt, combo):
    """的中する着順の集合。通常の6艇を想定した構造上の重なりだけを測る。"""
    parts = tuple(combo.split("-"))
    if bt == "place":
        return frozenset(order for order in ORDERS if combo in order[:2])
    if bt == "quinella":
        return frozenset(order for order in ORDERS if set(parts) == set(order[:2]))
    return frozenset(order for order in ORDERS if order[:len(parts)] == parts)


@lru_cache(maxsize=32768)
def correlation(a, b):
    """全120通りを等重みとした的中指標の相関係数。"""
    x, y = outcomes(*a), outcomes(*b)
    n, i, j = len(ORDERS), len(x), len(y)
    denom = sqrt(i*(n-i)*j*(n-j))
    return (n*len(x & y)-i*j)/denom if denom else 0.


def restrict(keys, limit):
    seen = Counter()
    out = []
    for bt, c in keys:
        if bt in ("win", "exacta", "trifecta"):
            if seen[c[0]] >= limit:
                continue
            seen[c[0]] += 1
        out.append((bt, c))
    return out


def variants(base, eligible):
    """順位は補正後期待値の降順。可変点数では見送りを含む全組を比較する。"""
    prices = {(bt, x["combo"]): x for bt, x in eligible}
    keys = list(prices)
    top = keys[:3]
    sizes = range(1, len(top)+1)
    deviations = {}
    for key, x in prices.items():
        p = x["adjusted_p"]
        deviations[key] = x["adjusted_odds"] * sqrt(p*(1-p))
    best, variable = [], []
    best_score, variable_score = float("-inf"), 0.
    for size in sizes:
        for group in combinations(keys, size):
            gain = sum(prices[k]["ev"] - 1 for k in group)
            variance = sum(deviations[k]**2 for k in group)
            overlap = 0.
            for a, b in combinations(group, 2):
                rho = max(0., correlation(a, b))
                variance += 2*rho*deviations[a]*deviations[b]
                overlap += rho
            # 同じ点数で正の相関を減らす方式と、点数自体も変える方式を分離。
            if size == len(top) and gain - .5*overlap > best_score:
                best_score = gain - .5*overlap
                best = list(group)
            if gain - .005*variance > variable_score:
                variable_score = gain - .005*variance
                variable = list(group)
    capped = {k: x["adjusted_p"] * min(ODDS_CAP, x["adjusted_odds"]) for k, x in prices.items()}
    limited = [k for k in sorted(keys, key=lambda k: -capped[k]) if capped[k] >= 1.1][:3]
    return dict(base=review.tickets(base), adaptive=top, head1=restrict(top, 1), head2=restrict(top, 2),
                top1=top[:1], top2=top[:2], diverse=best, variable=variable, limited=limited)


def score(choices, amounts, excluded):
    out = {}
    for name, bets in choices.items():
        keys = [tuple(x) for x in bets]
        paid = [amounts[k] for k in keys]
        hit = any(amounts[k] and k not in excluded for k in keys)
        out[name] = [len(keys), sum(paid), bool(hit), sorted(paid, reverse=True)[:3]]
    return out


def score_saved(choices, vp):
    amounts, excluded = {}, set()
    for bt, items in vp.items():
        for combo, _, _, _, yen, hit in items:
            amounts[bt, combo] = yen
            if yen and not hit:
                excluded.add((bt, combo))
    return score(choices, amounts, excluded)


class Comparison:
    def __init__(self):
        self.rows = defaultdict(list)
        self.biggest = defaultdict(list)
        self.counts = defaultdict(Counter)
        self.races = 0
        self.days = set()
        self.study = safety.Study(METHODS)

    def add(self, day, race, scores, detail=None):
        if not all(k in scores for k in METHODS):
            return
        self.study.add(day, race, scores, detail)
        self.races += 1
        self.days.add(str(day))
        for method in METHODS:
            n, paid, hit, top = scores[method]
            self.rows[method].append(monitor.row(day, race, n, paid, hit))
            self.biggest[method] = sorted(self.biggest[method]+top, reverse=True)[:3]
            self.counts[method][min(n, 3)] += 1

    def report(self):
        methods = {}
        for method, rows in self.rows.items():
            daily = defaultdict(lambda: [0, 0])
            for day, _, _, _, n, paid, _ in rows:
                daily[day][0] += n
                daily[day][1] += paid
            balance = 0
            curve = []
            for day in sorted(daily):
                n, paid = daily[day]
                balance += paid - 100*n
                curve.append(balance)
            summary = monitor.summary(rows)
            points = summary["points"]
            methods[method] = dict(points=points, net=balance, curve=curve, roi=summary["roi"],
                                   timed=summary["timed"], drawdown=summary["drawdown"],
                                   misses=summary["misses"], ci=review.interval(daily),
                                   counts=[self.counts[method][n] for n in range(4)],
                                   stress=(100+(balance-sum(self.biggest[method]))/points) if points else None)
        if not methods:
            return None
        return dict(races=self.races, dates=sorted(self.days), methods=methods)
