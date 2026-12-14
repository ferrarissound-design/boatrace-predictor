"""保存済みのモデル（site/data/model.json）で、1レース分の確率と買い目を出す。"""
import hashlib
import json

import numpy as np
import pandas as pd

from . import motor, scenario, venue
from .config import DATA
from .features import LABELS, raw_features
from .morning import Morning
from .live_boost import corrections, load_boost
from .places import probabilities, joint_markets
from .model import harville, picks, softmax_masked, value_picks

# 根拠の表示でまとめる特徴量
REASON_GROUP = {
    **{f: "選手のコース別成績" for f in ("course_runs", "course_win", "course_top2")},
    **{f"c{k}": "コース（この場の1着率込み）" for k in range(2, 7)},
    "vc": "コース（この場の1着率込み）",
    "A1": "級別", "A2": "級別", "B2": "級別",
    "loc_win": "当地勝率", "loc_missing": "当地勝率",
    "avg_st": "平均ST", "st_missing": "平均ST",
    "ex_diff": "展示タイム", "ex_best": "展示タイム",
    "wind_c1": "風・波とコース", "wind_out": "風・波とコース", "wave_c1": "風・波とコース",
    "form": "直近の調子", "form_missing": "直近の調子",
    "setsu_pts": "今節の調子", "setsu_n": "今節の調子", "setsu_missing": "今節の調子",
}
FORM_COLS = ("form", "form_missing", "setsu_pts", "setsu_n", "setsu_missing")


class Predictor:
    def __init__(self, *, live_boost=True):
        self.m = json.loads((DATA / "model.json").read_text())
        # 予想を記録する時のモデルの版（学習した日時）
        self.version = self.m.get("version") or self.m.get("created")
        self.motors = None
        self.local_model = None
        self.motor_model = None
        self.motor_id = None
        path = DATA / "motor_model.json"
        if path.exists():
            raw = path.read_bytes()
            model = json.loads(raw)
            if all((DATA / f).is_file() and hashlib.sha256((DATA / f).read_bytes()).hexdigest() == sha
                   for f, sha in model["base"].items()):
                self.motor_model = model
                self.motor_id = hashlib.sha256(raw).hexdigest()[:16]
        self.scenario = None
        path = DATA / "scenario_model.json"
        if path.exists():
            raw = path.read_bytes()
            self.scenario = json.loads(raw)
            self.scenario_id = hashlib.sha256(raw).hexdigest()[:16]
        self.morning = None
        path = DATA / "gbm_pre.json"
        if path.exists():
            self.morning = Morning(path, json.loads((DATA / "racer_course.json").read_text()))
        path = DATA / "places_model.json"
        self.places = None
        self.places_id = None
        if path.exists():
            raw = path.read_bytes()
            self.places = json.loads(raw)
            self.places_id = hashlib.sha256(raw).hexdigest()[:16]
        self.training = dict(pre=self.morning.model["training"][1] if self.morning else None, live=None)
        self.live_trees = {}
        self.earlier_podium = False
        if live_boost and self.morning:
            boost = load_boost(DATA, DATA / "gbm_live.json")
            if boost:
                self.version, self.live_trees, self.earlier_podium, self.training["live"] = boost
        st = json.loads((DATA / "racer_st.json").read_text())
        self.st = {int(k): v for k, v in st["ema"].items()}
        # 直近の調子。モデルが使う時だけ必要（旧モデルは使わない）
        fp = DATA / "racer_form.json"
        form = json.loads(fp.read_text()) if fp.exists() else {}
        self.form = {int(k): v for k, v in form.get("ema", {}).items()}
        self.form_date = form.get("as_of")
        self.uses_form = any(f in FORM_COLS for k in self.m["models"].values() for f in k["features"]) or \
            (self.places is not None and (
                any(f in FORM_COLS for f in self.places.get("features", ())) or
                any(f in FORM_COLS for f in (self.places.get("live") or {}).get("features", ()))
            ))
        if self.uses_form and not fp.exists():
            raise FileNotFoundError("モデルが直近の調子を使うのに racer_form.json が無い")

    def race(self, boats: list[dict], jcd: int, kind: str, weather: dict | None = None, *, timing=None) -> dict:
        """boats: 番組表の各艇（waku, toban, nat_win, loc_win, loc_2r, cls, motor_2r, boat_2r,
        weight, age）＋ live の時は course, exhibition"""
        mdl = self.m["models"][kind]
        if len(boats) < 2:
            raise ValueError("出走艇が2艇未満")
        df = pd.DataFrame(boats)
        df["jcd"] = jcd
        df["race_key"] = "r"
        df["avg_st"] = [self.st.get(int(t), np.nan) for t in df["toban"]]
        df["form"] = [self.form.get(int(t), np.nan) for t in df["toban"]]
        for c in ("setsu_pts", "setsu_n"):  # 番組表（交代時は出走表）の今節成績。無ければ不明扱い
            df[c] = pd.to_numeric(df[c], errors="coerce") if c in df else np.nan
        for c in ("course", "exhibition"):
            if c not in df:
                df[c] = np.nan
        df["wind"] = (weather or {}).get("wind")
        df["wave"] = (weather or {}).get("wave")  # cm（成績ファイルと同じ単位）
        df[["wind", "wave"]] = df[["wind", "wave"]].astype(float)
        if kind == "pre" and self.morning:
            feats = self.morning.model["features"]
            effects = self.morning.contributions(df)
        else:
            feats = mdl["features"]
            X = raw_features(df, kind, mdl["venue_course"], self.m["st_mean"], features=feats,
                             form_mean=self.m.get("form_mean"))
            W = mdl["weights"]
            Z = np.column_stack([(X[f].values - W[f]["mean"]) / W[f]["sd"] for f in feats])
            w = np.array([W[f]["w"] for f in feats])
            # 展示で大きく遅れた場合のみ減点。展示F・欠測には加点しない。
            if kind == "live" and "ex_st" in df:
                st = pd.to_numeric(df["ex_st"], errors="coerce")
                delay = (st - 0.15).clip(0, 0.25).fillna(0).to_numpy()
                Z = np.column_stack((Z, delay))
                w = np.append(w, -2.0)
            effects = Z * w
        place_delta = None
        if kind == "live" and self.live_trees:
            names, extra, place_delta = corrections(df, self.places["live"], self.morning.state,
                                                      self.live_trees, self.earlier_podium)
            if extra is not None:
                # 展示STの列がある場合も最後に保つ。
                effects = np.column_stack((effects[:, :len(feats)], extra, effects[:, len(feats):]))
                feats = feats + names
        motor_id = None
        if self.motors and self.motor_model and "motor_no" in df and (kind == "pre" or self.live_trees):
            delta, later = motor.corrections(df, self.motors, self.motor_model[kind], kind)
            effects = np.column_stack((effects[:, :len(feats)], delta, effects[:, len(feats):]))
            feats = feats + ["直近の機力"]
            if later is not None:
                place_delta = later if place_delta is None else place_delta + later
            motor_id = self.motor_id
        S = np.full((1, 6), 0.0)
        Mk = np.zeros((1, 6), dtype=bool)
        slots = df["waku"].values - 1
        S[0, slots] = effects.sum(axis=1)
        Mk[0, slots] = True
        p = softmax_masked(S, Mk)[0]
        # 根拠: 各艇について「寄与度のレース平均との差」を関係する特徴量ごとにまとめ、
        # 大きい順に上位3つ
        contrib = effects - effects.mean(axis=0)
        groups = {}
        for k, f in enumerate(feats):
            groups.setdefault(REASON_GROUP.get(f, LABELS.get(f, f)), []).append(k)
        if effects.shape[1] > len(feats):
            groups["展示スタート"] = [len(feats)]
        reasons = {}
        for i, wk in enumerate(df["waku"]):
            g = sorted(((name, float(contrib[i, ks].sum())) for name, ks in groups.items()),
                       key=lambda x: -x[1])[:3]
            reasons[int(wk)] = [dict(f=name, v=round(v, 3)) for name, v in g if v > 0.02]
        local = None
        if self.local_model and timing and kind == "pre":
            local = venue.predict(self.local_model, df.sort_values("waku"), *timing)
        outlook = None
        markets = None
        if self.places is not None and len(boats) >= 3:
            use_live = kind == "live" and isinstance(self.places.get("live"), dict)
            m = self.places["live"] if use_live else self.places
            p_kind = "live" if use_live else "pre"
            raw = raw_features(df.fillna(m["fill"]), p_kind, m["venue_course"], m["st_mean"],
                               features=m["features"], form_mean=m.get("form_mean"))
            z = (raw[m["features"]].to_numpy() - m["mean"]) / m["sd"]
            x = np.zeros((1, 6, z.shape[1]))
            x[0, slots] = z
            second, third = m["second"], m["third"]
            if place_delta is not None:
                delta = np.zeros((1, 6, 2))
                delta[0, slots] = place_delta
                x = np.dstack((x, delta))
                second = dict(second, weights=second["weights"] + [1., 0.])
                third = dict(third, weights=third["weights"] + [0., 1.])
            joint = probabilities(x, None, second, third, win=p[None, :], active=Mk[0])
            markets = joint_markets(joint[0], Mk[0])
            if kind == "pre" and self.scenario and self.morning and Mk.all():
                # 展開予測と組み合わせた候補は別に記録し、通常の買い目に混ぜない。
                forecast = scenario.forecast(self.scenario, df.sort_values("waku"))
                mix, bonus = scenario.ensemble(p[None, :], forecast, self.scenario)
                alt = probabilities(x, None, dict(second, scenario=bonus), third, win=mix)
                bets_alt = picks(mix[0], joint_markets(alt[0], Mk[0]))
                outlook = dict(model=self.scenario_id, through=self.scenario["training"][1],
                               methods=scenario.describe(forecast[0]),
                               picks={k: [b["combo"] for b in items] for k, items in bets_alt.items()})
        bets = picks(p, markets)
        if len(boats) < 3:
            bets["trifecta"] = []
            for key in ("exacta", "quinella"):
                bets[key] = [b for b in bets[key] if b["p"] > 0]
        return dict(p=[round(float(x), 4) for x in p], reasons=reasons, picks=bets, scenario=outlook, local=local,
                    learning=dict(training=self.training[kind], form=self.form_date,
                                  podium=bool(kind == "live" and self.earlier_podium
                                              and any(b.get("earlier_podium") for b in boats))),
                    motor_model=motor_id, places_model=self.places_id if markets is not None else None,
                    # 期待値重視の買い目を後から計算するための各券種の確率（保存はしない）
                    markets=(markets if markets is not None else harville(p), p))

    @staticmethod
    def value(res: dict, odds: dict) -> dict:
        """race() の結果と直前オッズから、期待値重視の買い目"""
        markets, p = res["markets"]
        return value_picks(p, odds, markets)


def adjust_third(res: dict, odds: dict) -> dict:
    """締切前の3連単上位6点のオッズで、1・2着ごとの3着分布だけを補正する。"""
    top = res["picks"]["trifecta"]
    if len(top) != 6:
        return res
    prices = {item["combo"]: odds.get(item["combo"]) for item in top}
    if any(o is None or not np.isfinite(o) or o < 1 for o in prices.values()):
        return res

    (ex, qu, tri, top2), p = res["markets"]
    adjusted = tri.copy()
    # 推定支持率とモデル確率の幾何平均。上位外は元の重みを維持する。
    pairs = set()
    for combo, price in prices.items():
        key = tuple(int(w) - 1 for w in combo.split("-"))
        adjusted[key] = float(np.sqrt(tri[key] * (0.75 / price)))
        pairs.add(key[:2])
    for pair in pairs:
        keys = [k for k in tri if k[:2] == pair]
        scale = ex[pair] / sum(adjusted[k] for k in keys)
        for k in keys:
            adjusted[k] *= scale

    markets = ex, qu, adjusted, top2
    return dict(res, markets=(markets, p), picks=picks(p, markets),
                third_adjustment=dict(version="odds-v1", prices=prices))
