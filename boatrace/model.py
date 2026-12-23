"""条件付きロジット（各艇のスコアをsoftmaxして1着確率）と、Harville方式の組み合わせ確率。"""
import itertools
import re

import numpy as np
from scipy.optimize import minimize

PERMS3 = list(itertools.permutations(range(6), 3))   # 3連単 120通り
PERMS2 = list(itertools.permutations(range(6), 2))   # 2連単 30通り
COMBS2 = list(itertools.combinations(range(6), 2))   # 2連複 15通り


def to_tensor(X: np.ndarray, race_idx: np.ndarray, slot: np.ndarray, n_races: int):
    """(艇行列) → (レース数, 6, 特徴量) とマスク"""
    T = np.zeros((n_races, 6, X.shape[1]))
    M = np.zeros((n_races, 6), dtype=bool)
    T[race_idx, slot] = X
    M[race_idx, slot] = True
    return T, M


def softmax_masked(S, M):
    S = np.where(M, S, -np.inf)
    S = S - S.max(axis=1, keepdims=True)
    P = np.exp(S)
    return P / P.sum(axis=1, keepdims=True)


def fit(T, M, y, l2=1.0):
    """y: 各レースの1着の枠スロット(0-5)。戻り値: 重み(標準化後の特徴量に対する)"""
    n, _, k = T.shape

    def f(w):
        S = T @ w
        P = softmax_masked(S, M)
        ll = np.log(P[np.arange(n), y] + 1e-15).sum()
        G = T[np.arange(n), y].sum(axis=0) - np.einsum("rb,rbk->k", P, T)
        return -ll + l2 * w @ w, -G + 2 * l2 * w

    r = minimize(f, np.zeros(k), jac=True, method="L-BFGS-B", options=dict(maxiter=500))
    return r.x


def win_probs(T, M, w):
    return softmax_masked(T @ w, M)


def harville(p: np.ndarray):
    """1着確率(6) → 2連単(30), 2連複(15), 3連単(120), 複勝(=2着以内)(6) の確率"""
    p = np.asarray(p, dtype=float)
    ex = {}
    for i, j in PERMS2:
        d = 1 - p[i]
        ex[(i, j)] = p[i] * p[j] / d if d > 1e-12 else 0.0
    tri = {}
    for i, j, k in PERMS3:
        d1, d2 = 1 - p[i], 1 - p[i] - p[j]
        tri[(i, j, k)] = p[i] * p[j] / d1 * p[k] / d2 if d1 > 1e-12 and d2 > 1e-12 else 0.0
    qu = {(i, j): ex[(i, j)] + ex[(j, i)] for i, j in COMBS2}
    top2 = np.array([p[i] + sum(ex[(j, i)] for j in range(6) if j != i) for i in range(6)])
    return ex, qu, tri, top2


def picks(p, markets=None):
    """確率の高い順の買い目。単勝1点・複勝1点・2連単3点・2連複3点・3連単6点。"""
    ex, qu, tri, top2 = harville(p) if markets is None else markets
    srt = lambda d, n: sorted(d.items(), key=lambda kv: -kv[1])[:n]
    fmt = lambda t: "-".join(str(i + 1) for i in t)
    order = np.argsort(-np.asarray(p))
    return dict(
        win=[dict(combo=str(order[0] + 1), p=round(float(p[order[0]]), 4))],
        place=[dict(combo=str(int(np.argmax(top2)) + 1), p=round(float(top2.max()), 4))],
        exacta=[dict(combo=fmt(k), p=round(float(v), 4)) for k, v in srt(ex, 3)],
        quinella=[dict(combo=fmt(k), p=round(float(v), 4)) for k, v in srt(qu, 3)],
        trifecta=[dict(combo=fmt(k), p=round(float(v), 4), band=band(v)) for k, v in srt(tri, 6)],
    )


# 期待値重視の買い目: 期待値（予測確率 × オッズ）が EV_MIN 以上で、確率が最低ラインを
# 超えるものを期待値の高い順に、券種ごとの上限点数まで。極端な低確率の組は、予測確率の
# わずかな誤差で期待値が大きくぶれるので除く
EV_MIN = 1.0
VALUE_MIN_P = dict(win=0.05, place=0.10, exacta=0.02, quinella=0.03, trifecta=0.008)
VALUE_MAX = dict(win=1, place=1, exacta=3, quinella=3, trifecta=6)


def market_probs(p, markets=None) -> dict:
    """券種ごとの {組番: 予測確率}（組番の書き方は公式のオッズ表と同じ。2連複は小さい枠が先）"""
    ex, qu, tri, top2 = harville(p) if markets is None else markets
    fmt = lambda t: "-".join(str(i + 1) for i in t)
    return dict(
        win={str(i + 1): float(p[i]) for i in range(len(p))},
        place={str(i + 1): float(top2[i]) for i in range(len(top2))},
        exacta={fmt(k): float(v) for k, v in ex.items()},
        quinella={fmt(sorted(k)): float(v) for k, v in qu.items()},
        trifecta={fmt(k): float(v) for k, v in tri.items()},
    )


def value_picks(p, odds: dict, markets=None) -> dict:
    """期待値重視の買い目。odds: {券種: {組番: オッズ}}（複勝は下限オッズ）。
    条件を満たす組が無い券種は空リスト（見送り）。"""
    probs = market_probs(p, markets)
    out = {}
    for bt, mx in VALUE_MAX.items():
        cands = []
        for c, pr in probs[bt].items():
            o = (odds.get(bt) or {}).get(c)
            if o is None or pr < VALUE_MIN_P[bt]:
                continue
            ev = pr * o
            if ev >= EV_MIN:
                cands.append((ev, pr, o, c))
        cands.sort(key=lambda x: (-x[0], -x[1]))
        out[bt] = [dict(combo=c, p=round(pr, 4), odds=o, ev=round(ev, 3)) for ev, pr, o, c in cands[:mx]]
    return out


def band(p: float) -> str:
    """3連単の確率帯。3連単120通りの平均は約0.8%。"""
    if p >= 0.08:
        return "本命"
    if p >= 0.03:
        return "中穴"
    return "大穴"


def refunded_bet(note: str) -> bool:
    """券種全体の返還。特定の返還艇が記された注記とは区別する。"""
    if not note:
        return False
    text = re.sub(r"\s+", "", note)
    return "不成立" in text or "全額返還" in text or text in ("返還", "返還100", "返還100円", "全返還")


def settle(bet_type: str, combo: str, pay: dict, refund_boats: set) -> int:
    """100円買った時の払戻（円）。返還艇を含む買い目は100円返還。"""
    if any(int(c) in refund_boats for c in combo.split("-")):
        return 100
    note = pay.get(bet_type + "_note") or ""
    if refunded_bet(note):
        return 100
    if "特払" in note:
        amount = re.search(r"特払(?:い)?\s*([0-9]+)", note)
        return int(amount[1]) if amount else 70
    return winning_payout(bet_type, combo, pay)


def winning_payout(bet_type: str, combo: str, pay: dict) -> int:
    """的中した組番の払戻のみ。返還と特払いは的中に含めない。"""
    note = pay.get(bet_type + "_note") or ""
    if refunded_bet(note) or "特払" in note:
        return 0
    for x in pay.get(bet_type, []) or []:
        a, b = x["combo"], combo
        if bet_type == "quinella":
            a, b = "-".join(sorted(a.split("-"))), "-".join(sorted(b.split("-")))
        if a == b:
            return int(x["yen"])
    return 0


def shortlist_three(items):
    """3連単6点から3点を選ぶ。表示順は従来のモデル確率順を維持する。"""
    if len(items) != 6 or len({x["combo"] for x in items}) != 6:
        return []
    for x in items:
        p, odds = x.get("p"), x.get("odds")
        if not (p and 0 < p <= 1 and odds and np.isfinite(odds) and odds >= 1):
            return []
    # 確率の重み25%、オッズの逆数の重み75%。順位付け専用。
    best = sorted(items, key=lambda x: x["p"] ** 0.25 / x["odds"] ** 0.75, reverse=True)[:3]
    return [x["combo"] for x in items if x in best]
