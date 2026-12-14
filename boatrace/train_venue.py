"""場ごとに共通モデルからの差分を正則化して学習する。"""
import json

import numpy as np
import pandas as pd
from scipy.special import softmax

from . import tides, venue
from .compare_gbm import course_history
from .compare_motor import fit_delta, pre_baseline
from .compare_places import complete
from .config import WORK
from .model import fit, settle
from .train import load


def history(races, entries):
    e = entries[~entries.finish_code.str.startswith("K")]
    result = e.race_key.map(races.set_index("race_key").kimarite)
    data = pd.DataFrame(dict(t=e.toban, z=e.waku.map(venue.zone), day=e.date, runs=1))
    for m in venue.METHODS:
        data[m] = (result.eq(m) & e.finish.eq(1)).astype(int)
    keys = ["t", "z", "day"]
    daily = data.groupby(keys).sum()
    grouped = daily.groupby(level=[0, 1])
    before = grouped.cumsum() - daily
    counts = {f"{t}-{z}": v.tolist() for (t, z), v in grouped.sum().iterrows()}
    return before.reindex(pd.MultiIndex.from_frame(data[keys])).set_axis(e.index), counts


def train(x, order, venues):
    mu, sd = x.mean(axis=(0, 1)), x.std(axis=(0, 1))
    sd[sd < 1e-5] = 1.
    z = (x - mu) / sd
    w = fit(z, np.ones(z.shape[:2], dtype=bool), order[:, 0], l2=20.)
    weights = {}
    for j in np.unique(venues):
        take = venues == j
        local = z[take]
        delta = fit_delta(local @ w, local / 20, order[take], 0, None) / 20
        weights[str(j)] = (w + delta).tolist()
    return dict(mean=mu.tolist(), scale=sd.tolist(), weights=weights, shared=w.tolist())


def score(p, order, pay):
    chosen = p.argmax(1)
    return dict(n=len(chosen), hits=int((chosen == order[:, 0]).sum()),
                loss=float(-np.log(p[np.arange(len(p)), order[:, 0]]).mean()),
                roi=float(pay[np.arange(len(p)), chosen].mean()))


def run(races, entries, split):
    past, counts = history(races, entries)
    rows, order = complete(entries[~entries.finish_code.str.startswith("K")])
    race = races.set_index("race_key").loc[rows.race_key.iloc[::6]]
    phases = np.array([tides.phase(j, d, t) for j, d, t in zip(race.jcd, race.date, race.deadline)])
    x = venue.matrix(rows, past.loc[rows.index].to_numpy(), phases.repeat(6)).reshape(len(order), 6, -1)
    j = race.jcd.to_numpy()
    tr = (race.date < split).to_numpy()
    va = ~tr
    if not tr.any() or not va.any():
        raise ValueError("期間が不正")
    report = dict(split=split, end=entries.date.max(), tides=int((phases[va] >= 0).sum()), scores={})
    pay = np.array([[settle("win", str(w), json.loads(item), set()) for w in range(1, 7)]
                    for item in race.pay[va]])
    refunds = rows.finish_code.str[0].isin(["F", "L", "K"]).to_numpy().reshape(-1, 6)[va]
    pay[refunds] = 100
    def record(name, p):
        report["scores"][name] = score(p, order[va], pay)
    for size, label in ((14, "venue"), (18, "style"), (42, "tide")):
        data = x[:, :, :size]
        m = train(data[tr], order[tr], j[tr])
        z = (data[va] - m["mean"]) / m["scale"]
        if size == 14:
            record("shared", softmax(z @ m["shared"], axis=1))
        w = np.array([m["weights"][str(a)] for a in j[va]])
        p = softmax(np.einsum("ijk,ik->ij", z, w), axis=1)
        record(label, p)
    pred = pre_baseline(entries[entries.date < split], course_history(entries))
    other, _, raw = pred(entries[entries.date >= split])
    assert np.array_equal(other.race_key.to_numpy(), rows.race_key.to_numpy().reshape(-1,6)[va].ravel())
    base = softmax(raw, axis=1)
    record("gbm", base)
    record("mixed", .8 * base + .2 * p)
    report["venues"] = {}
    for a in np.unique(j[va]):
        mask = j[va] == a
        report["venues"][str(a)] = {key: score(prob[mask], order[va][mask], pay[mask])
                                    for key, prob in (("gbm", base), ("venue", p))}
    model = train(x, order, j)
    model.update(through=entries.date.max(), days=[], counts=counts)
    return model, report


if __name__ == "__main__":
    races, entries, _ = load()
    model, report = run(races, entries, "2025-12-05")
    print(report["scores"], flush=True)
    (WORK / "venue_model.json").write_text(json.dumps(model, allow_nan=False) + "\n")
    (WORK / "venue_report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
