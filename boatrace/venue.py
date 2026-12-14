"""場別の単勝モデル。選手の決まり手は同じ枠区分の前日までの出走数を分母にする。"""
import numpy as np
from scipy.special import softmax

from . import tides

METHODS = ("逃げ", "差し", "まくり", "まくり差し")


def zone(w):
    return 1 if w == 1 else 2 if w <= 4 else 5


def update(state, day, races, entries):
    if day <= state["through"] or day in state["days"]:
        return
    methods = {(r["jcd"], r["rno"]): r.get("kimarite") for r in races}
    for b in entries:
        if b["finish_code"].startswith("K"):
            continue
        key = f'{b["toban"]}-{zone(b["waku"])}'
        counts = state["counts"].setdefault(key, [0] * 5)
        counts[0] += 1
        method = methods.get((b["jcd"], b["rno"]))
        if b["finish"] == 1 and method in METHODS:
            counts[1 + METHODS.index(method)] += 1
    state["days"].append(day)


def matrix(rows, history, phases):
    lane = np.eye(6)[rows.waku.to_numpy()-1]
    feats = []
    for name, fill in (("nat_win", 5), ("loc_win", 5), ("avg_st", .17), ("form", 5),
                       ("setsu_pts", 5), ("motor_2r", 33), ("boat_2r", 33), ("weight", 52)):
        feats.append(rows[name].astype(float).fillna(fill).to_numpy())
    rates = history[:, 1:] / (history[:, :1] + 20)
    water = np.column_stack([lane * (phases == i)[:, None] for i in range(4)])
    return np.column_stack((lane, *feats, rates, water))


def predict(model, rows, date, deadline):
    jcd = int(rows.jcd.iloc[0])
    if date <= model["through"] or any(d >= date for d in model["days"]):
        return None
    if str(jcd) not in model["weights"] or list(rows.waku) != list(range(1, 7)):
        return None
    phase = tides.phase(jcd, date, deadline)
    counts = [model["counts"].get(f"{t}-{zone(w)}", [0]*5) for t, w in zip(rows.toban, rows.waku)]
    x = matrix(rows, np.array(counts), np.full(6, phase))
    scores = (x - model["mean"]) / model["scale"] @ model["weights"][str(jcd)]
    p = softmax(scores)
    return dict(p=p.round(5).tolist(), counts=counts, through=model["through"],
                tide=dict(port=tides.STATIONS[jcd][1], phase=tides.PHASES[phase]) if phase >= 0 else None)
