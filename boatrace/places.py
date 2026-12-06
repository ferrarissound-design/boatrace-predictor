"""朝予想の2・3着用条件付きロジット。枠は内部では0始まり。"""
import numpy as np
from scipy.optimize import minimize
from scipy.special import logsumexp, softmax

from .model import PERMS3

ORDERS = np.asarray(PERMS3)
COMBOS = ["-".join(str(i + 1) for i in order) for order in PERMS3]


def fit_stage(x, order, rank, l2=1.0):
    """rank=1 は2着、2は3着。先着枠ごとに候補枠への補正を学ぶ。"""
    if rank not in (1, 2) or not len(x) or l2 <= 0:
        raise ValueError("学習データ、着順、正則化を確認してください")
    n, _, d = x.shape
    rows = np.arange(n)
    y = order[:, rank]
    previous = order[:, :rank]
    used = np.zeros((n, 6), dtype=bool)
    used[rows[:, None], previous] = True
    if used[rows, y].any():
        raise ValueError("同じ艇が複数の着順に含まれています")

    def objective(w):
        bias = w[d:].reshape(rank, 6, 6)
        scores = x @ w[:d]
        for j in range(rank):
            scores += bias[j, previous[:, j]]
        scores[used] = -np.inf
        norm = logsumexp(scores, axis=1)
        loss = (norm - scores[rows, y]).sum()
        residual = np.exp(scores - norm[:, None])
        residual[rows, y] -= 1
        grad = np.empty_like(w)
        grad[:d] = np.einsum("nb,nbd->d", residual, x)
        offsets = grad[d:].reshape(rank, 6, 6)
        for j in range(rank):
            for b in range(6):
                offsets[j, :, b] = np.bincount(previous[:, j], residual[:, b], minlength=6)
        return loss + l2 * (w @ w), grad + 2 * l2 * w

    result = minimize(objective, np.zeros(d + rank * 36), jac=True,
                      method="L-BFGS-B", options={"maxiter": 500})
    if not result.success:
        raise RuntimeError(result.message)
    return dict(weights=result.x[:d].tolist(),
                bias=result.x[d:].reshape(rank, 6, 6).tolist())


def probabilities(x, first, second=None, third=None, *, win=None, active=None):
    """6艇の全120通りを列挙する。両段を省略すると現行Harvilleと等価。"""
    if (second is None) != (third is None):
        raise ValueError("2着と3着のモデルはセットで指定してください")
    # 本番では既存の朝／直前モデルの1着分布をそのまま使う。
    active = np.ones(6, dtype=bool) if active is None else np.asarray(active, dtype=bool)
    if active.sum() < 3:
        raise ValueError("3連単には3艇以上必要です")
    if win is None:
        win = softmax(np.where(active, x @ first, -np.inf), axis=1)
    s2 = x @ (second["weights"] if second else first)
    s3 = x @ (third["weights"] if third else first)
    b2 = np.asarray(second["bias"] if second else np.zeros((1, 6, 6)))
    b3 = np.asarray(third["bias"] if third else np.zeros((2, 6, 6)))
    out = np.zeros((len(x), 6, 6, 6))
    for i in np.flatnonzero(active):
        scores = s2 + b2[0, i]
        scores[:, ~active] = -np.inf
        scores[:, i] = -np.inf
        pair = win[:, i, None] * softmax(scores, axis=1)
        for j in np.flatnonzero(active):
            if i == j:
                continue
            scores = s3 + b3[0, i] + b3[1, j]
            scores[:, ~active] = -np.inf
            scores[:, [i, j]] = -np.inf
            out[:, i, j, :] = pair[:, j, None] * softmax(scores, axis=1)
    return out[(slice(None), *ORDERS.T)]


def joint_markets(probs, active):
    """3連単の同時分布を合計し、各券種の確率を整合させる。"""
    if not np.isfinite(probs).all() or (probs < 0).any() or not np.isclose(probs.sum(), 1):
        raise ValueError("着順確率が不正です")
    tri = {order: float(p) for order, p in zip(PERMS3, probs) if all(active[i] for i in order)}
    ex, qu = {}, {}
    top2 = np.zeros(6)
    for (i, j, _), p in tri.items():
        pair = min(i, j), max(i, j)
        ex[i, j] = ex.get((i, j), 0.) + p
        qu[pair] = qu.get(pair, 0.) + p
        top2[i] += p
        top2[j] += p
    return ex, qu, tri, top2
