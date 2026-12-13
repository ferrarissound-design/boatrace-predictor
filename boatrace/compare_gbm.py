"""朝の1着モデルを時系列で比較する。公開モデルは変更しない。"""
import json

import numpy as np
import pandas as pd

from .compare_features import bands, paired, score, summary
from .config import WORK
from .features import venue_course_table
from .model import fit, softmax_masked, to_tensor, win_probs
from .train import REFUND_CODES, design, load, standardize


def course_history(entries):
    """過去の実進入を集計し、前日までの選手×コース成績を当日の枠で引く。"""
    keys = ["toban", "course", "date"]
    d = entries.loc[entries.course.between(1, 6) & ~entries.finish_code.str.startswith("K"),
                    keys + ["finish"]].copy()
    d["starts"] = 1
    d["wins"] = d.finish.eq(1).astype(int)
    d["top2"] = d.finish.isin([1, 2]).astype(int)
    cols = ["starts", "wins", "top2"]
    daily = d.groupby(keys)[cols].sum()
    # その日に実際には進入しなかったコースも検索できるようにする。
    query = pd.MultiIndex.from_frame(entries[["toban", "waku", "date"]].set_axis(keys, axis=1))
    daily = daily.reindex(daily.index.union(query.unique()), fill_value=0).sort_index()
    past = (daily.groupby(level=[0, 1]).cumsum() - daily).reindex(query)
    past.index = entries.index
    # 少数出走時は固定の事前分布（全艇均等、20走分）へ縮める。
    n = past.starts
    return pd.DataFrame(dict(course_runs=np.log1p(n), course_win=(past.wins + 20/6) / (n + 20),
                             course_top2=(past.top2 + 20/3) / (n + 20)))


def boost(x, mask, y, valid, active, rounds):
    """レース内softmaxの負の対数尤度を最適化。欠場艇は学習行に含めない。"""
    import lightgbm as lgb

    labels = (np.arange(6) == y[:, None])[mask].astype(float)
    scores = np.zeros(mask.shape)

    def objective(raw, data):
        scores[mask] = raw
        p = softmax_masked(scores, mask)[mask]
        return p - labels, np.maximum(p * (1 - p), 1e-6)

    params = dict(objective=objective, num_leaves=15, min_data_in_leaf=300,
                  learning_rate=.05, lambda_l2=5., num_threads=2, verbosity=-1,
                  deterministic=True, force_col_wise=True, seed=42)
    tree = lgb.train(params, lgb.Dataset(x[mask], label=labels), num_boost_round=rounds)
    raw = np.zeros(active.shape)
    raw[active] = tree.predict(valid[active], raw_score=True, num_threads=2)
    return softmax_masked(raw, active)


def run(races, entries, split="2025-12-05", rounds=150):
    history = course_history(entries)
    tr = entries[entries.date < split]
    va = entries[entries.date >= split]
    if tr.empty or va.empty:
        raise ValueError("学習期間と検証期間が必要です")
    vc = venue_course_table(tr, "waku")
    st, form = tr.avg_st.mean(), tr.form.mean()

    def matrix(frame, mu=None, sd=None):
        x, keys, idx, slot, y = design(frame, "pre", vc, st, form)
        base_width = len(x.columns)
        z, mu, sd = standardize(x.join(history.loc[x.index]), mu, sd)
        t, mask = to_tensor(z, idx, slot, len(keys))
        ok = y >= 0
        return t[ok], mask[ok], y[ok], keys[ok], mu, sd, base_width

    x, mask, y, _, mu, sd, width = matrix(tr)
    valid, active, target, keys, *_ = matrix(va, mu, sd)
    pay = races[races.date >= split].set_index("race_key").pay.map(json.loads).to_dict()
    refund = va[va.finish_code.str[0].isin(REFUND_CODES)].groupby("race_key").waku.apply(set).to_dict()
    report = dict(train=[tr.date.min(), tr.date.max()], validation=[va.date.min(), va.date.max()],
                  train_races=len(y), valid_races=len(target), waku1_acc=float((target == 0).mean()),
                  rounds=rounds, models={})
    for name, size in (("logit", width), ("logit_course", None),
                       ("gbm", width), ("gbm_course", None)):
        a, b = x[:, :, :size], valid[:, :, :size]
        if name.startswith("logit"):
            p = win_probs(b, active, fit(a, mask, y))
        else:
            p = boost(a, mask, y, b, active, rounds)
        if not np.isfinite(p).all() or not np.allclose(p.sum(axis=1), 1) or p[~active].any():
            raise ValueError("1着確率が不正です")
        rows = score(p, target, keys, pay, refund)
        if len(rows) != len(target):
            raise ValueError("払戻データが欠けています")
        metrics = summary(rows)
        if name == "logit":
            base = rows
        else:
            metrics["vs_logit"] = paired(base, rows)
        if name == "gbm":
            gbm = rows
        if name == "gbm_course":
            metrics["vs_gbm"] = paired(gbm, rows)
        print(name, metrics, flush=True)
        report["models"][name] = dict(metrics, calibration=bands(rows))
    return report


if __name__ == "__main__":
    races, entries, _ = load()
    result = run(races, entries)
    (WORK / "gbm_report.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
