"""2/3着の場別残差を時系列で比較する研究。運用モデルやデータは書き換えない。

既存の直前LightGBM構成を最初の期間で学習、次の期間で場別補正だけを学ぶ。
最後の1年で同じレース・同じ6組を比較する。実際の先着艇は学習と3着等の
条件付き診断のみに使用し、予測時は120通りを列挙する。
"""
import json
import numpy as np
from scipy.special import softmax

from .config import WORK
from .model import PERMS3
from .places import probabilities
from .review import interval

ORDERS = np.asarray(PERMS3)
PRIOR = 20.0  # 1セル当たりの擬似観測。少数の場・着順は補正なしに縮める。


def cube(p):
    x = np.zeros((len(p), 6, 6, 6), dtype=float)
    x[(slice(None), *ORDERS.T)] = p
    return x


def fit_offsets(p, venues, order, prior=PRIOR):
    """各場で先着艇を条件とした期待件数と観測件数の平滑比。校正期間のみ。"""
    if prior <= 0 or not len(p) or not np.isfinite(p).all() or (p <= 0).any():
        raise ValueError("positive joint probabilities and prior required")
    if (not np.allclose(p.sum(1), 1) or len(order) != len(p) or len(venues) != len(p)
            or not np.isin(venues, np.arange(1, 25)).all()
            or not np.isin(order, np.arange(6)).all()
            or not np.all(np.diff(np.sort(order, axis=1), axis=1) > 0)):
        raise ValueError("invalid venue, order or mass")
    n = np.arange(len(p))
    v = np.asarray(venues) - 1
    i, j, k = np.asarray(order).T
    joint = cube(p)
    pair = joint.sum(3)
    q2 = pair[n, i] / pair[n, i].sum(axis=1, keepdims=True)
    q3 = joint[n, i, j] / joint[n, i, j].sum(axis=1, keepdims=True)
    e2, a2 = np.zeros((24, 6, 6)), np.zeros((24, 6, 6))
    e3, a3 = np.zeros((24, 6, 6, 6)), np.zeros((24, 6, 6, 6))
    np.add.at(e2, (v, i), q2)
    np.add.at(a2, (v, i, j), 1)
    np.add.at(e3, (v, i, j), q3)
    np.add.at(a3, (v, i, j, k), 1)
    return (np.clip((a2 + prior)/(e2 + prior), .5, 2.),
            np.clip((a3 + prior)/(e3 + prior), .5, 2.))


def apply_offsets(p, venues, offsets):
    """全120組に補正し、各1着の確率を厳密に維持。実着順を入力しない。"""
    if not np.isin(venues, np.arange(1, 25)).all():
        raise ValueError("invalid venue")
    v = np.asarray(venues)-1
    old = cube(p)
    pair = old.sum(3)
    win = pair.sum(2)
    pair_new = pair * offsets[0][v]
    pair_new = np.divide(pair_new, pair_new.sum(2, keepdims=True),
                         out=np.zeros_like(pair_new), where=pair_new.sum(2, keepdims=True)>0)
    pair_new *= win[:, :, None]
    third = old * offsets[1][v]
    prob = np.divide(third, third.sum(3, keepdims=True), out=np.zeros_like(third),
                     where=third.sum(3, keepdims=True)>0) * pair_new[:, :, :, None]
    return prob[(slice(None), *ORDERS.T)]


def metrics(p, order):
    n = np.arange(len(p))
    i, j, k = np.asarray(order).T
    actual = cube(p)[n, i, j, k]
    c = cube(p)
    pair = c.sum(3)
    q2 = pair[n,i]/pair[n,i].sum(1, keepdims=True)
    q3 = c[n,i,j]/c[n,i,j].sum(1, keepdims=True)
    chosen = ORDERS[np.argsort(-p, axis=1, kind="stable")[:, :6]]
    return dict(tri_hit=(chosen == order[:,None,:]).all(2).any(1).astype(int),
                tri_loss=-np.log(actual),
                second_hit=(q2.argmax(1)==j).astype(int), second_loss=-np.log(q2[n,j]),
                third_hit=(q3.argmax(1)==k).astype(int), third_loss=-np.log(q3[n,k]))


def compare(p, venues, order, dates, offsets):
    # 分布は事前に生成され、正解は採点だけに使われる。
    pred = apply_offsets(p, venues, offsets)
    if not np.allclose(cube(p).sum((2,3)), cube(pred).sum((2,3))):
        raise ValueError("winner marginal changed")
    base, new = metrics(p, order), metrics(pred, order)
    result = dict(races=len(order), days=len(set(dates)))
    for key in base:
        diff = new[key]-base[key]
        pairs = {str(d):(int(np.sum(dates==d)), float(diff[dates==d].sum())) for d in np.unique(dates)}
        result[key] = dict(current=float(base[key].mean()), candidate=float(new[key].mean()),
                           delta=float(diff.mean()), paired95=interval(pairs, decimals=6))
        if key.endswith("_hit"):
            result[key].update(current_hits=int(base[key].sum()), candidate_hits=int(new[key].sum()))
    return result


def predict_period(races, entries, history, first, places, trees):
    """既存の直前モデルと同じ特徴量・後着補正。検証データは学習には使わない。"""
    from .compare_live_gbm import matrices, STAGES
    from .train import REFUND_CODES
    rows, order, scores, z, x = matrices(entries, history, first, places)
    extra = [trees[k].predict(x.reshape(-1,x.shape[-1]), raw_score=True,
                             num_threads=2).reshape(scores.shape) for k in STAGES]
    win = softmax(scores+extra[0], axis=1)
    xx = np.dstack((z, extra[1], extra[2]))
    second = dict(places["second"], weights=places["second"]["weights"]+[1.,0.])
    third = dict(places["third"], weights=places["third"]["weights"]+[0.,1.])
    joint = np.concatenate([probabilities(xx[start:start+512], None, second, third,
                                        win=win[start:start+512])
                            for start in range(0,len(order),512)])
    result = races.set_index("race_key").pay
    mask = ~rows.finish_code.str[0].isin(REFUND_CODES).to_numpy().reshape(-1,6).any(1)
    keys = rows.race_key.to_numpy()[::6]
    for idx, key in enumerate(keys):
        if not mask[idx]:
            continue
        pay = json.loads(result.at[key])
        tri, w = pay.get("trifecta") or [], pay.get("win") or []
        actual = "-".join(str(i+1) for i in order[idx])
        mask[idx] = (len(tri)==1 and len(w)==1 and tri[0]["combo"]==actual
                     and w[0]["combo"]==actual[0] and all(pay[t][0]["yen"]>0 and not pay.get(t+"_note")
                                                        for t in ("trifecta","win")))
    return joint[mask], rows.jcd.to_numpy()[::6][mask], order[mask], rows.date.to_numpy()[::6][mask]


def main():
    from .compare_gbm import course_history
    from .compare_live_gbm import baseline, train_stages
    from .train import load
    races, entries, _ = load()
    tr = entries[entries.date < "2024-12-05"]
    cal = entries[(entries.date >= "2024-12-05") & (entries.date < "2025-12-05")]
    hold = entries[entries.date >= "2025-12-05"]
    if any(x.empty for x in (tr, cal, hold)):
        raise ValueError("学習・校正・検証の3期間が必要です")
    history = course_history(entries)
    print("baseline training",tr.date.min(),tr.date.max(), flush=True)
    first, places = baseline(tr)
    trees = train_stages(tr, history, first, places, 80)
    print("calibration",cal.date.min(),cal.date.max(), flush=True)
    jp,venue,order,dates = predict_period(races, cal, history, first, places, trees)
    offsets=fit_offsets(jp,venue,order)
    report=dict(train=[tr.date.min(),tr.date.max()], calibration=[str(dates.min()),str(dates.max())],
                calibration_races=len(order), prior=PRIOR,
                candidate="venue conditional residual (second/third)")
    del jp,venue,order,dates
    print("holdout",hold.date.min(),hold.date.max(),flush=True)
    p,venues,order,dates = predict_period(races,hold,history,first,places,trees)
    report["validation"]=[str(dates.min()),str(dates.max())]
    report["metrics"]=compare(p,venues,order,dates,offsets)
    m=report["metrics"]
    report["eligible_for_forward_test"]=(m["races"]>=1000 and m["days"]>=30
         and m["tri_hit"]["paired95"] is not None and m["tri_hit"]["paired95"][0]>0
         and m["tri_loss"]["paired95"][1]<=0)
    print(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False),flush=True)
    (WORK/"venue_positions_report.json").write_text(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False)+"\n")


if __name__=="__main__":
    main()
