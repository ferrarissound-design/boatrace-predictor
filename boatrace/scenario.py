"""朝の番組と前日までの成績で、1着枠と決まり手の同時分布を推定する。"""
import numpy as np
from scipy.special import softmax

METHODS = ("逃げ", "差し", "まくり", "まくり差し", "その他")
BLEND = .20


def matrix(rows):
    """入力順は各レースの1〜6枠。本番の進入・ST・着順は参照しない。"""
    if len(rows) % 6 or not (rows.waku.to_numpy().reshape(-1, 6) == np.arange(1, 7)).all():
        raise ValueError("1〜6枠順の6艇が必要です")

    def values(name, default):
        return rows[name].astype(float).fillna(default).to_numpy().reshape(-1, 6)

    st = values("avg_st", .17)
    power = values("nat_win", 5.)
    motor = values("motor_2r", 33.)
    venue = rows.jcd.to_numpy()[::6, None] == np.arange(1, 25)
    return np.column_stack((venue, st, power, motor, values("loc_win", 0.),
                            values("form", 5.), values("setsu_pts", 5.), values("setsu_n", 0.),
                            values("boat_2r", 33.), values("weight", 52.),
                            -np.diff(st), np.diff(power), np.diff(motor)))


def forecast(model, rows):
    x = (matrix(rows) - model["mean"]) / model["scale"]
    for w, b in model["layers"][:-1]:
        x = np.maximum(x @ w + b, 0.)
    w, b = model["layers"][-1]
    joint = np.zeros((len(x), 6 * len(METHODS)))
    joint[:, model["classes"]] = softmax(x @ w + b, axis=1)
    return joint.reshape(-1, 6, len(METHODS))


def ensemble(win, joint, model):
    """各1着枠の決まり手の構成に応じ、平常時からの2着枠の変化だけを加える。"""
    marginal = joint.sum(axis=2)
    mix = (1 - BLEND) * win + BLEND * marginal
    conditional = joint / np.maximum(marginal[:, :, None], 1e-12)
    second = np.einsum("nim,imj->nij", conditional, model["second"])
    ratio = second / np.maximum(model["normal"], 1e-12)
    return mix, BLEND * np.log(np.clip(ratio, .5, 2.))


def describe(joint):
    return [dict(name=name, p=round(float(joint[:, i].sum()), 5),
                 lane=int(joint[:, i].argmax()) + 1 if i < 4 else None)
            for i, name in enumerate(METHODS)]
