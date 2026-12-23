"""LightGBMと6艇を同時に見るニューラルネットの時系列比較。"""
import json

import numpy as np

from . import motor, scenario
from .compare_gbm import course_history
from .compare_motor import fit_variants
from .compare_places import complete, evaluate_variants
from .config import WORK
from .train import load


def labels(races, rows):
    keys = rows.race_key.to_numpy()[::6]
    raw = races.set_index("race_key").kimarite.reindex(keys).fillna("").str.replace(r"\s+", "", regex=True)
    if raw.isin(scenario.METHODS + ("抜き", "恵まれ")).mean() < .8:
        raise ValueError("決まり手を確認できないレースが多すぎます")
    codes = {s: i for i, s in enumerate(scenario.METHODS)}
    return raw.map(codes).fillna(len(codes)-1).astype(int).to_numpy()


def fit(races, entries):
    from sklearn.neural_network import MLPClassifier
    from sklearn.preprocessing import StandardScaler

    rows, order = complete(entries[~entries.finish_code.str.startswith("K")])
    method = labels(races, rows)
    x = scenario.matrix(rows)
    scale = StandardScaler().fit(x)
    net = MLPClassifier(hidden_layer_sizes=(64, 32), batch_size=512, max_iter=35,
                        alpha=.1, random_state=42, early_stopping=True, n_iter_no_change=5)
    net.fit(scale.transform(x), order[:, 0] * len(scenario.METHODS) + method)
    counts = np.zeros((6, len(scenario.METHODS), 6))
    np.add.at(counts, (order[:, 0], method, order[:, 1]), 1)
    normal = counts.sum(axis=1) + 1 - np.eye(6)
    normal /= normal.sum(axis=1, keepdims=True)
    second = counts + 100 * normal[:, None, :]
    second /= second.sum(axis=2, keepdims=True)
    return dict(training=[entries.date.min(), entries.date.max()], classes=net.classes_.tolist(),
                mean=scale.mean_.tolist(), scale=scale.scale_.tolist(),
                layers=[[a.tolist(), b.tolist()] for a, b in zip(net.coefs_, net.intercepts_)],
                normal=normal.tolist(), second=second.tolist()), np.bincount(method, minlength=5)


def loss(p, y):
    return float(-np.log(np.maximum(p[np.arange(len(y)), y], 1e-12)).mean())


def compare(races, entries, split):
    tr = entries[entries.date < split]
    model, counts = fit(races, tr)
    print("学習時の決まり手", counts, flush=True)
    table, _ = motor.windows(motor.daily_stats(entries))
    rows, order, base, _, _ = fit_variants(entries, split, "pre", course_history(entries), table)
    z, _, second, third, win = base["both"]
    joint = scenario.forecast(model, rows)
    mix, bonus = scenario.ensemble(win, joint, model)
    variants = dict(current=base["both"], blend=(z, None, second, third, mix),
                    scenario=(z, None, dict(second, scenario=bonus), third, mix))
    n, days, metrics, diff, matched = evaluate_variants(races, rows, order, variants, return_mask=True)
    y = order[matched, 0]
    for name, variant in variants.items():
        p = variant[-1][matched]
        metrics[name].update(first_hits=int((p.argmax(1) == y).sum()), first_loss=loss(p, y))
    method = labels(races, rows)[matched]
    prior = np.broadcast_to(counts / counts.sum(), (len(method), len(counts)))
    prob = joint[matched].sum(axis=1)
    a, b = metrics["current"], metrics["scenario"]
    return dict(training=model["training"], validation=[rows.date.min(), rows.date.max()],
                days=days, races=n, first_races=n, metrics=metrics,
                method=dict(prior_loss=loss(prior, method), loss=loss(prob, method),
                            hits=int((prob.argmax(1) == method).sum()),
                            counts=np.bincount(method, minlength=5).tolist()),
                delta=diff("current", "scenario"), blend=scenario.BLEND,
                accepted=bool(n >= 30000 and days >= 300 and b["first_loss"] < a["first_loss"]
                              and b["first_hits"] >= a["first_hits"] and b["hits"] >= a["hits"]
                              and b["log_loss"] < a["log_loss"] and b["roi_pct"] >= a["roi_pct"]))


def refresh(races, entries, old):
    """決まり手の予測を、両モデルの学習期間より後の同じレースで比較。"""
    cutoff = old["training"][1]
    dates = sorted(d for d in entries.date.unique() if d > cutoff)
    if len(dates) < 14:
        return None, dict(current=cutoff, accepted=False, reason="insufficient_new_days")
    split = dates[-7]
    new, _ = fit(races, entries[entries.date < split])
    va = entries[entries.date >= split]
    rows, order = complete(va[~va.finish_code.str.startswith("K")])
    y = labels(races, rows)

    def score(model):
        joint = scenario.forecast(model, rows)
        p = joint.sum(axis=1)
        return dict(loss=loss(p, y), hits=int((p.argmax(1) == y).sum()),
                    first_loss=loss(joint.sum(axis=2), order[:, 0]))

    a, b = score(old), score(new)
    accepted = (len(y) >= 500 and b["loss"] < a["loss"] and b["hits"] >= a["hits"]
                and b["first_loss"] <= a["first_loss"])
    report = dict(current=cutoff, candidate=new["training"][1], validation=[split, dates[-1]],
                  races=len(y), metrics=dict(current=a, candidate=b), accepted=accepted)
    return (new if accepted else None), report


if __name__ == "__main__":
    races, entries, _ = load()
    print(races.kimarite.value_counts(dropna=False).head(12), flush=True)
    report = compare(races, entries, "2025-12-05")
    print(json.dumps(report, allow_nan=False), flush=True)
    (WORK / "scenario_report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    model, _ = fit(races, entries)
    (WORK / "scenario_model.json").write_text(json.dumps(model, allow_nan=False) + "\n")
