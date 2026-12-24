"""朝の1着モデルを時系列で比較する。公開モデルは変更しない。"""
import json

import numpy as np
import pandas as pd

from .compare_features import bands, paired, score, summary
from .compare_places import complete, evaluate_variants, fit_places, inputs
from .config import WORK
from .features import venue_course_table
from .model import fit, softmax_masked, to_tensor, win_probs
from .train import REFUND_CODES, design, excluded_labels, load, standardize, winner_mask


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


def train_tree(x, mask, y, rounds, offset=None):
    """レース内softmaxの負の対数尤度を最適化。欠場艇は学習行に含めない。"""
    import lightgbm as lgb

    labels = (np.arange(6) == y[:, None])[mask].astype(float)
    scores = np.zeros(mask.shape)
    initial = 0. if offset is None else offset[mask]

    def objective(raw, data):
        scores[mask] = raw + initial
        p = softmax_masked(scores, mask)[mask]
        return p - labels, np.maximum(p * (1 - p), 1e-6)

    params = dict(objective=objective, num_leaves=15, min_data_in_leaf=300,
                  learning_rate=.05, lambda_l2=5., num_threads=2, verbosity=-1,
                  deterministic=True, force_col_wise=True, seed=42)
    return lgb.train(params, lgb.Dataset(x[mask], label=labels), num_boost_round=rounds)


def boost(x, mask, y, valid, active, rounds):
    tree = train_tree(x, mask, y, rounds)
    raw = np.zeros(active.shape)
    raw[active] = tree.predict(valid[active], raw_score=True, num_threads=2)
    return softmax_masked(raw, active)


def compare_trifecta(races, tr, va, keys, predictions):
    """本番と同じ2・3着モデルを学習期間だけで固定し、1着分布の変更を評価。"""
    model = fit_places(tr)
    rows, order = complete(va)
    ids = pd.Index(keys).get_indexer(rows.race_key.to_numpy()[::6])
    if (ids < 0).any():
        raise ValueError("1着の予測がないレースがあります")
    x = inputs(rows, model)
    variants = {name: (x, None, model["second"], model["third"], p[ids])
                for name, p in predictions.items()}
    n, days, metrics, diff = evaluate_variants(races, rows, order, variants)
    return dict(races=n, days=days, metrics=metrics,
                vs_logit={name: diff("logit", name) for name in variants if name != "logit"})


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
        ok = winner_mask(y)
        return t[ok], mask[ok], y[ok], keys[ok], mu, sd, base_width, excluded_labels(y)

    x, mask, y, _, mu, sd, width, train_excluded = matrix(tr)
    # 欠測の補完には学習期間の平均を使う。
    valid, active, target, keys, *_, excluded = matrix(va.fillna(mu[["motor_2r", "boat_2r"]]), mu, sd)
    pay = races[races.date >= split].set_index("race_key").pay.map(json.loads).to_dict()
    refund = va[va.finish_code.str[0].isin(REFUND_CODES)].groupby("race_key").waku.apply(set).to_dict()
    report = dict(train=[tr.date.min(), tr.date.max()], validation=[va.date.min(), va.date.max()],
                  train_excluded_labels=train_excluded, excluded_labels=excluded,
                  train_races=len(y), valid_races=len(target), waku1_acc=float((target == 0).mean()),
                  rounds=rounds, models={})
    predictions = {}
    for name, size in (("logit", width), ("logit_course", None),
                       ("gbm", width), ("gbm_course", None)):
        a, b = x[:, :, :size], valid[:, :, :size]
        if name.startswith("logit"):
            p = win_probs(b, active, fit(a, mask, y))
        else:
            p = boost(a, mask, y, b, active, rounds)
        if not np.isfinite(p).all() or not np.allclose(p.sum(axis=1), 1) or p[~active].any():
            raise ValueError("1着確率が不正です")
        predictions[name] = p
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
    report["places"] = compare_trifecta(races, tr, va, keys, predictions)
    return report


def candidate(report):
    """1着の的中率・対数損失の改善を確認し、3連単が悪化しない候補に限る。"""
    tri = report["places"]["metrics"]
    eligible = []
    for name in ("gbm", "gbm_course"):
        diff = report["models"][name]["vs_logit"]
        if (diff["top1_points"]["ci95"][0] > 0 and diff["logloss"]["ci95"][1] < 0
                and tri[name]["hits"] >= tri["logit"]["hits"]
                and tri[name]["log_loss"] <= tri["logit"]["log_loss"]):
            eligible.append(name)
    return min(eligible, key=lambda k: report["models"][k]["logloss"], default=None)


def export_candidate(entries, name, rounds):
    """検証後の全期間学習。公開用ファイルは上書きしない。"""
    vc = venue_course_table(entries, "waku")
    st, fm = entries.avg_st.mean(), entries.form.mean()
    x, keys, idx, slot, y = design(entries, "pre", vc, st, fm)
    totals = {}
    if name == "gbm_course":
        x = x.join(course_history(entries).loc[x.index])
        past = entries[entries.course.between(1, 6) & ~entries.finish_code.str.startswith("K")]
        counts = past.assign(starts=1, wins=past.finish.eq(1), top2=past.finish.isin([1, 2]))
        for (toban, course), row in counts.groupby(["toban", "course"])[["starts", "wins", "top2"]].sum().iterrows():
            totals[f"{int(toban)}-{int(course)}"] = [int(v) for v in row]
    z, mu, sd = standardize(x)
    t, mask = to_tensor(z, idx, slot, len(keys))
    ok = winner_mask(y)
    tree = train_tree(t[ok], mask[ok], y[ok], rounds)
    return dict(name=name, totals=totals, training=[entries.date.min(), entries.date.max()],
                features=list(x.columns), mean=mu.to_dict(), sd=sd.to_dict(),
                venue_course=vc, st_mean=st, form_mean=fm, tree=tree.model_to_string())


if __name__ == "__main__":
    races, entries, _ = load()
    result = run(races, entries)
    result["candidate"] = candidate(result)
    (WORK / "gbm_report.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    if result["candidate"]:
        model = export_candidate(entries, result["candidate"], result["rounds"])
        (WORK / "gbm_candidate.json").write_text(json.dumps(model, allow_nan=False))
