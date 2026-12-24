"""現行の朝・直前モデルの各着順に直近の機力を足し、時系列で比較する。"""
import json

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import logsumexp, softmax

from . import motor
from .compare_gbm import course_history, train_tree
from .compare_live_gbm import baseline, matrices, train_stages, STAGES
from .compare_places import complete, evaluate_variants, fit_places, inputs, interval
from .config import WORK
from .features import venue_course_table
from .model import to_tensor
from .train import design, load, standardize, winner_mask


def pre_baseline(tr, history):
    vc = venue_course_table(tr, "waku")
    st, fm = tr.avg_st.mean(), tr.form.mean()
    x, keys, idx, slot, y = design(tr, "pre", vc, st, fm)
    z, mu, sd = standardize(x.join(history.loc[x.index]))
    t, mask = to_tensor(z, idx, slot, len(keys))
    ok = winner_mask(y)
    tree = train_tree(t[ok], mask[ok], y[ok], 150)

    def predict(frame):
        rows, order = complete(frame[~frame.finish_code.str.startswith("K")])
        raw = design(rows.fillna(mu[["motor_2r", "boat_2r"]]), "pre", vc, st, fm)[0]
        z = standardize(raw.join(history.loc[rows.index]), mu, sd)[0]
        return rows, order, tree.predict(z, raw_score=True, num_threads=2).reshape(-1, 6)
    return predict


def fit_delta(scores, x, order, rank, stage):
    """既存スコアを固定し、先着艇を除いた条件付き対数損失で機力の係数だけを学習。"""
    ids = np.arange(len(order))
    scores = scores.copy()
    for j in range(rank):
        scores += np.asarray(stage["bias"][j])[order[:, j]]
        scores[ids, order[:, j]] = -np.inf
    if stage and "pair_bias" in stage:
        scores += np.asarray(stage["pair_bias"])[order[:, 0], order[:, 1]]
    target = order[:, rank]

    def objective(w):
        s = scores + x @ w
        loss = (logsumexp(s, axis=1) - s[ids, target]).sum()
        residual = softmax(s, axis=1)
        residual[ids, target] -= 1
        return loss + .5 * w @ w, np.einsum("ij,ijk->k", residual, x) + w
    result = minimize(objective, np.zeros(x.shape[-1]), method="L-BFGS-B", jac=True)
    if not result.success:
        raise RuntimeError(result.message)
    return result.x


def fit_variants(entries, split, kind, hist, table):
    tr, va = entries[entries.date < split], entries[entries.date >= split]
    if kind == "live":
        first, places = baseline(tr)
        trees = train_stages(tr, hist, first, places, 80)
    else:
        pre = pre_baseline(tr, hist)
        places = fit_places(tr)
    second, third = places["second"], places["third"]

    def build(frame):
        if kind == "live":
            rows, order, scores, z, x = matrices(frame, hist, first, places)
            add = [trees[k].predict(x.reshape(-1, x.shape[2]), num_threads=2).reshape(scores.shape)
                   for k in STAGES]
            scores += add[0]
            z = np.dstack((z, add[1], add[2]))
        else:
            rows, order, scores = pre(frame)
            z = inputs(rows, places)
        extra = motor.lookup(rows, table)
        if kind == "live":
            extra = motor.with_exhibition(extra, rows)
        return rows, order, scores, z, extra.to_numpy().reshape(len(order), 6, -1), list(extra)

    if kind == "live":
        second = dict(second, weights=second["weights"] + [1., 0.])
        third = dict(third, weights=third["weights"] + [0., 1.])
    _, order, scores, z, x, names = build(tr)
    sd = x.std(axis=(0, 1))
    sd[sd < 1e-8] = 1
    coefs = []
    for rank, stage in enumerate((None, second, third)):
        offset = scores if rank == 0 else z @ stage["weights"]
        coefs.append(fit_delta(offset, x / sd, order, rank, stage) / sd)
    rows, order, scores, z, x, _ = build(va)
    old, new = softmax(scores, axis=1), softmax(scores + x @ coefs[0], axis=1)

    def variant(k):
        return (np.concatenate([z, x], axis=2), None,
                dict(second, weights=second["weights"] + coefs[1].tolist()),
                dict(third, weights=third["weights"] + coefs[2].tolist()), k)
    variants = dict(base=(z, None, second, third, old), first=(z, None, second, third, new),
                    places=variant(old), both=variant(new))
    return rows, order, variants, names, coefs


def compare(races, entries, split, kind, hist, table):
    rows, order, variants, names, coefs = fit_variants(entries, split, kind, hist, table)
    old, new = variants["base"][-1], variants["both"][-1]
    n, days, metrics, diff, matched = evaluate_variants(races, rows, order, variants, return_mask=True)
    y = order[matched, 0]
    old, new = old[matched], new[matched]
    first_metrics = {}
    for name, p in (("base", old), ("new", new)):
        first_metrics[name] = dict(hits=int((p.argmax(1) == y).sum()),
                                   loss=float(-np.log(p[np.arange(len(y)), y]).mean()))
    delta = (new.argmax(1) == y).astype(int) - (old.argmax(1) == y)
    by_day = pd.DataFrame(dict(day=rows.date.to_numpy()[::6][matched], delta=delta)).groupby("day").delta
    return dict(races=n, days=days, first_races=len(y), first=first_metrics, metrics=metrics,
                first_ci=interval(by_day.agg(["count", "sum"]).T.to_dict("list")),
                vs_base={k: diff("base", k) for k in variants if k != "base"},
                features=names, weights=np.array(coefs).tolist())


if __name__ == "__main__":
    races, entries, _ = load()
    hist = course_history(entries)
    daily = motor.daily_stats(entries)
    table, resets = motor.windows(daily)
    split = "2025-12-05"
    report = dict(start=entries.date.min(), split=split, end=entries.date.max(), venue_resets=resets)
    for kind in ("pre", "live"):
        report[kind] = compare(races, entries, split, kind, hist, table)
        print(kind, report[kind], flush=True)
    (WORK / "motor_report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
