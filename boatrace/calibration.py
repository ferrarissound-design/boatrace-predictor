"""締切前の比較用確率と買い目。着順・払戻を使う集計とは分離する。"""
from collections import Counter, defaultdict
from itertools import combinations, permutations
from math import exp, isfinite, log, sqrt

from .model import market_probs

MIN_SAMPLES = 100
RIDGE = 25.
METHODS = ("raw", "probability", "price", "both")
BOATS = "123456"
COMBOS = dict(win=list(BOATS),
              exacta=["-".join(x) for x in permutations(BOATS, 2)],
              quinella=["-".join(x) for x in combinations(BOATS, 2)],
              trifecta=["-".join(x) for x in permutations(BOATS, 3)])


def gap(p, odds):
    # 損益分岐確率を上回るほど大きくなる。極端な倍率の影響は制限する。
    return min(2., max(0., log(p*odds)))


class Training:
    """複勝を除く全券種から共通の傾きを推定し、適用可否は券種別に検証。"""
    def __init__(self):
        self.count = Counter()
        self.held_out = Counter()
        self.gain = Counter()
        self.info = self.score = 0.

    def learn(self, bt, p, odds, yen, hit):
        if bt == "place" or not 0 < p < 1 or odds < 1 or (yen and not hit):
            return
        x = gap(p, odds)
        self.count[bt] += 1
        self.score += (hit-p)*x
        self.info += p*(1-p)*x*x

    def evaluate(self, bt, p, odds, hit, coef):
        # その日より前だけで学習した補正を、当日の共通候補で採点する。
        if bt in coef and odds >= 1:
            proposed = adjust(coef[bt], p, odds)
            self.held_out[bt] += 1
            self.gain[bt] += (p-hit)**2 - (proposed-hit)**2

    def enabled(self):
        return [bt for bt in sorted(self.held_out) if self.held_out[bt] >= MIN_SAMPLES and self.gain[bt] > 0]

    def merge(self, other):
        self.held_out.update(other.held_out)
        self.gain.update(other.gain)
        self.count.update(other.count)
        self.score += other.score
        self.info += other.info

    def fit(self):
        # 元の対数オッズをオフセットとした正則化ロジスティック回帰の1ステップ。
        slope = min(0., self.score/(self.info+RIDGE))
        return {bt: slope for bt, n in self.count.items() if n >= MIN_SAMPLES}


def adjust(coef, p, odds):
    if coef is None or not 0 < p < 1 or odds < 1:
        return p
    return p/(p+(1-p)*exp(-max(-.7, coef*gap(p, odds))))


def market(odds):
    """全通りに有効な単一倍率がある券種だけ、逆数を正規化。複勝は対象外。"""
    book = {}
    for bt, combos in COMBOS.items():
        quotes = odds.get(bt) or {}
        if all(quotes.get(c) and isfinite(quotes[c]) and quotes[c] >= 1 for c in combos):
            total = sum(1/quotes[c] for c in combos)
            book[bt] = {c: 1/quotes[c]/total for c in combos}
    return book


def trifecta(probs, book):
    """1着分布を固定し、各着順の条件付き確率だけ市場と幾何平均する。"""
    tri = probs["trifecta"]
    if not all(k in book for k in ("exacta", "trifecta")) or not all(tri.get(c, 0) > 0 for c in COMBOS["trifecta"]):
        return None
    pair = Counter()
    first = Counter()
    for c, p in tri.items():
        pair[c[:3]] += p
        first[c[0]] += p

    def blend(model, offered, prefix, target):
        weights = {c: sqrt(p*offered[c]) for c, p in model.items()}
        totals = Counter()
        for c, w in weights.items():
            totals[c[:prefix]] += w
        return {c: w*target[c[:prefix]]/totals[c[:prefix]] for c, w in weights.items()}

    second = blend(pair, book["exacta"], 1, first)
    third = blend(tri, book["trifecta"], 3, pair)
    return dict(current=tri, second={c: p*second[c[:3]]/pair[c[:3]] for c, p in tri.items()},
                third=third, both={c: p*second[c[:3]]/pair[c[:3]] for c, p in third.items()})


def forecast(value, audit, policy, res=None, odds=None):
    book = market(odds or {})
    candidates = []
    for bt, items in value.items():
        for x in items:
            c, p, o = x["combo"], x["p"], x["odds"]
            if (bt, c) not in audit or o < 1:
                continue
            _, _, prev, _, _, price = audit[bt, c]
            full = adjust(policy.correction.get(bt), p, o)
            prob = full if bt in policy.enabled else p
            ref = book.get(bt, {}).get(c)
            candidates.append([bt, c, round(prev, 7), round(prob, 7), round(price, 5),
                               round(ref, 8) if ref else None, round(full, 7)])
    # 同じ候補・同じ期待値下限・同じ上限点数で、補正だけを変える。
    raw = {(bt, x["combo"]): (x["p"], x["odds"]) for bt, items in value.items() for x in items}
    ranking = defaultdict(list)
    for bt, c, _, prob, price, _, _ in candidates:
        p, o = raw[bt, c]
        for name, ev in zip(METHODS, (p*o, prob*o, p*price, prob*price)):
            if ev >= 1.1:
                ranking[name].append((-ev, bt, c))
    picks = {name: [[bt, c] for _, bt, c in sorted(ranking[name])[:3]] for name in METHODS}
    orders = None
    if res and res.get("markets") and all(k in book for k in ("exacta", "trifecta")):
        markets, p = res["markets"]
        dist = trifecta(market_probs(p, markets), book) if all(p) else None
        if dist:
            orders = {k: sorted(mx, key=mx.get, reverse=True)[:6] for k, mx in dist.items()}
            orders["current"] = [x["combo"] for x in res["picks"]["trifecta"]]
    return dict(candidates=candidates, picks=picks, orders=orders)
