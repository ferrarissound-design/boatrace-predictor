"""直前の1〜3着ごとに既存の条件付きロジットをLightGBMで補正する。"""
import hashlib
import json

import numpy as np
import pandas as pd
from scipy.special import softmax

from .compare_gbm import course_history, train_tree
from .compare_places import complete, evaluate_variants, fit_places, inputs, interval
from .config import DATA, WORK
from .train import fit_kind, load, with_waku_course

STAGES = ("first", "second", "third")


def baseline(entries):
    st, fm = entries.avg_st.mean(), entries.form.mean()
    w, mu, sd, vc, _ = fit_kind(entries, "live", st, 1., "actual", fm)
    first = dict(st_mean=st, form_mean=fm, weights=w, features=list(mu.index),
                 mean=mu, sd=sd, venue_course=vc, fill=mu[["motor_2r", "boat_2r"]].to_dict())
    return first, fit_places(entries, "live", live_course="waku")


def matrices(entries, history, first, places):
    # 現行比較と同様、進入は枠番で代用。欠場のあるレースは全方式で除く。
    rows, order = complete(entries[~entries.finish_code.str.startswith("K")])
    rows = with_waku_course(rows)
    scores = inputs(rows, first, "live") @ first["weights"]
    z = inputs(rows, places, "live")
    extra = history.loc[rows.index].to_numpy().reshape(len(order), 6, -1)
    return rows, order, scores, z, np.concatenate([z, extra], axis=2)


def train_stages(entries, history, first, places, rounds):
    _, order, scores, z, x = matrices(entries, history, first, places)
    mask = np.ones_like(scores, dtype=bool)
    models = {}
    for rank, name in enumerate(STAGES):
        if rank:
            # 学習時の先着艇は条件付き分布のオフセットと除外マスクだけに使う。
            stage = places[name]
            scores = z @ stage["weights"]
            for j in range(rank):
                scores += np.asarray(stage["bias"][j])[order[:, j]]
            if "pair_bias" in stage:
                scores += np.asarray(stage["pair_bias"])[order[:, 0], order[:, 1]]
        y = order[:, rank]
        models[name] = train_tree(x, mask, y, rounds, offset=scores)
        mask[np.arange(len(order)), y] = False
    return models


def compare(races, entries, split="2025-12-05", rounds=80):
    tr = entries[entries.date < split]
    va = entries[entries.date >= split]
    if tr.empty or va.empty:
        raise ValueError("学習・検証期間を確認してください")
    history = course_history(entries)
    first, places = baseline(tr)
    trees = train_stages(tr, history, first, places, rounds)
    rows, order, scores, z, x = matrices(va, history, first, places)
    corrections = [trees[k].predict(x.reshape(-1, x.shape[-1]), num_threads=2).reshape(scores.shape)
                   for k in STAGES]
    old = softmax(scores, axis=1)
    new = softmax(scores + corrections[0], axis=1)
    augmented = np.dstack((z, corrections[1], corrections[2]))
    second, third = places["second"], places["third"]
    updated = (augmented, None, dict(second, weights=second["weights"] + [1., 0.]),
               dict(third, weights=third["weights"] + [0., 1.]))
    variants = dict(base=(z, None, second, third, old), first=(z, None, second, third, new),
                    places=(*updated, old), both=(*updated, new))
    n, days, metrics, diff, matched = evaluate_variants(races, rows, order, variants, return_mask=True)
    result = {}
    y = order[matched, 0]
    old, new = old[matched], new[matched]
    for label, p in (("base", old), ("first", new)):
        result[label] = dict(hits=int((p.argmax(1) == y).sum()),
                             loss=float(-np.log(p[np.arange(len(y)), y]).mean()))
    deltas = (new.argmax(1) == y).astype(int) - (old.argmax(1) == y).astype(int)
    g = pd.DataFrame(dict(day=rows.date.to_numpy()[::6][matched], delta=deltas)).groupby("day").delta
    result["delta_ci95"] = interval(g.agg(["count", "sum"]).T.to_dict("list"))
    return dict(train=[tr.date.min(), tr.date.max()], valid=[va.date.min(), va.date.max()],
                rounds=rounds, first_races=len(y), first=result, races=n, days=days, metrics=metrics,
                vs_base={k: diff("base", k) for k in ("first", "places", "both")},
                vs_first=diff("first", "both"))


def deployed_first(m):
    first = m["models"]["live"].copy()
    w = first["weights"]
    first.update(st_mean=m["st_mean"], form_mean=m["form_mean"],
                 fill={k: w[k]["mean"] for k in ("motor_2r", "boat_2r")})
    for name, key in (("weights", "w"), ("mean", "mean"), ("sd", "sd")):
        first[name] = [w[k][key] for k in first["features"]]
    return first


def export(entries, rounds):
    """比較には使わない全期間の既存係数を基準に、運用候補を別途学習。"""
    paths = [DATA / "model.json", DATA / "places_model.json"]
    m, pm = [json.loads(p.read_text()) for p in paths]
    training = [entries.date.min(), entries.date.max()]
    if m["final_fit"] != training or pm["training"] != training:
        raise ValueError("学習期間が既存モデルと一致しません")
    first = deployed_first(m)
    trees = train_stages(entries, course_history(entries), first, pm["live"], rounds)
    return dict(training=training, base=[hashlib.sha256(p.read_bytes()).hexdigest() for p in paths],
                trees={k: t.model_to_string() for k, t in trees.items()})


if __name__ == "__main__":
    races, entries, _ = load()
    report = compare(races, entries)
    print(report, flush=True)
    (WORK / "live_report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    model = export(entries, report["rounds"])
    (WORK / "live_candidate.json").write_text(json.dumps(model, allow_nan=False))
