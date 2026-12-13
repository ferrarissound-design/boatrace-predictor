"""既存の直前モデルと対で使うLightGBMの着順別補正。"""
import hashlib
import json
import warnings

import numpy as np

from .features import raw_features
from .morning import course_features


def load_boost(folder, path):
    """再学習で元モデルが変わったときは古い補正を適用しない。"""
    if not path.exists():
        return None
    raw = path.read_bytes()
    model = json.loads(raw)
    files = [folder / name for name in ("model.json", "places_model.json")]
    if any(not f.exists() for f in files) or model["base"] != [hashlib.sha256(f.read_bytes()).hexdigest()
                                                               for f in files]:
        warnings.warn("直前モデルが更新されたため、旧版用のLightGBM補正を停止します")
        return None
    import lightgbm as lgb

    trees = {name: lgb.Booster(model_str=s) for name, s in model["trees"].items()}
    version = "live-gbm-" + hashlib.sha256(raw).hexdigest()[:16]
    return version, trees, model.get("earlier_podium", False), model["training"][1]


def corrections(df, model, state, trees, earlier_podium=False):
    """補正は枠番ベース。展示進入・展示STは基準モデルで反映する。"""
    data = df.assign(course=df.waku).fillna(model["fill"])
    raw = raw_features(data, "live", model["venue_course"], model["st_mean"],
                       features=model["features"], form_mean=model["form_mean"])
    z = (raw[model["features"]].to_numpy() - model["mean"]) / model["sd"]
    history = course_features(df, state)
    x = np.column_stack((z, history.to_numpy()))
    names = model["features"] + list(history)
    if earlier_podium:
        podium = df["earlier_podium"].fillna(0) if "earlier_podium" in df else np.zeros(len(df))
        x = np.column_stack((x, podium))
        names.append("当日の前走成績")
    effects = None
    if "first" in trees:
        effects = trees["first"].predict(x, pred_contrib=True, num_threads=1)[:, :-1]
    places = None
    if "second" in trees:
        places = np.column_stack([trees[k].predict(x, raw_score=True, num_threads=1)
                                  for k in ("second", "third")])
    return names, effects, places
