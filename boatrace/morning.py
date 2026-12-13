"""朝の1着用LightGBM。選手の実進入別成績を当日の枠番で参照する。"""
import hashlib
import json

import numpy as np
import pandas as pd

from .features import FEATURES, raw_features


def add_results(state, date, entries):
    """学習期間外の成績を1日1回だけ加算する。遅れて届いた日も取り込む。"""
    if date <= state["through"] or date in state["days"]:
        return
    for e in entries:
        course = e.get("course")
        if course not in range(1, 7) or e["finish_code"].startswith("K"):
            continue
        row = state["totals"].setdefault(f'{e["toban"]}-{int(course)}', [0, 0, 0])
        row[0] += 1
        row[1] += int(e["finish"] == 1)
        row[2] += int(e["finish"] in (1, 2))
    state["days"].append(date)


class Morning:
    def __init__(self, path, state):
        import lightgbm as lgb

        raw = path.read_bytes()
        self.version = "gbm-" + hashlib.sha256(raw).hexdigest()[:16]
        self.model = json.loads(raw)
        self.tree = lgb.Booster(model_str=self.model.pop("tree"))
        self.state = state
        if self.model["name"] == "gbm_course" and state["through"] > self.model["training"][1]:
            raise ValueError("コース成績の集計基準日が朝モデルの学習終了日より後です")

    def contributions(self, df):
        m = self.model
        fill = {k: m["mean"][k] for k in ("motor_2r", "boat_2r")}
        raw = raw_features(df.fillna(fill), "pre", m["venue_course"], m["st_mean"],
                           features=FEATURES["pre"], form_mean=m["form_mean"])
        if m["name"] == "gbm_course":
            raw = raw.join(course_features(df, self.state))
        z = (raw[m["features"]] - pd.Series(m["mean"])) / pd.Series(m["sd"])
        # SHAP寄与度の総和は生スコア。全艇共通の切片はsoftmaxで相殺される。
        return self.tree.predict(z[m["features"]].to_numpy(), pred_contrib=True, num_threads=1)[:, :-1]

def course_features(df, state):
    """朝・直前とも選手の前日までの成績を枠番で引く。"""
    totals = state["totals"]
    n, wins, top2 = np.array([totals.get(f"{t}-{w}", [0, 0, 0])
                               for t, w in zip(df.toban, df.waku)]).T
    return pd.DataFrame(dict(course_runs=np.log1p(n), course_win=(wins + 20/6) / (n + 20),
                             course_top2=(top2 + 20/3) / (n + 20)), index=df.index)
