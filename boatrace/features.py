"""特徴量。学習（過去データ）と当日予想で同じ関数を使う。

2種類のモデルを作る:
  pre  : 朝の番組表だけで予想（コース=枠番、展示・気象なし）
  live : 直前情報あり（コース=進入、展示タイム、風速・波高）

調子の特徴量（2026-12-08 追加。compare_features.py の比較で効果を確認したもの）
  form  : 直近の調子。前日までの着順点の指数移動平均（選手ごと、節をまたぐ）
  setsu : 今節の調子。今節の前日までの平均着順点と出走数
          学習・当日予想とも番組表（B）の「今節成績」欄から計算する（選手交代時は出走表ページ）
着順点は一般戦の 1着10・2着8・3着6・4着4・5着2・6着1。F・L・欠場・失格・転覆などは数えない。
"""
import re
import unicodedata

import numpy as np
import pandas as pd

LABELS = {
    "c2": "2コース", "c3": "3コース", "c4": "4コース", "c5": "5コース", "c6": "6コース",
    "vc": "この場のこのコースの1着率", "nat_win": "全国勝率", "loc_win": "当地勝率",
    "nat_2r": "全国2連率", "loc_2r": "当地2連率",
    "loc_missing": "当地の実績なし", "A1": "A1級", "A2": "A2級", "B2": "B2級",
    "avg_st": "平均ST（速いほど＋）", "st_missing": "ST実績なし", "motor_2r": "モーター2連率",
    "boat_2r": "ボート2連率", "weight": "体重", "age": "年齢",
    "wind_c1": "風速×1コース", "wind_out": "風速×外コース(4-6)", "wave_c1": "波高×1コース",
    "ex_diff": "展示タイム（速いほど＋）", "ex_best": "展示タイム1位",
    "form": "直近の着順点（指数平均）", "form_missing": "直近の成績なし",
    "setsu_pts": "今節の平均着順点", "setsu_n": "今節の出走数", "setsu_missing": "今節の初出走",
}
BASE = ["c2", "c3", "c4", "c5", "c6", "vc", "nat_win", "loc_win", "loc_missing",
        "A1", "A2", "B2", "avg_st", "st_missing", "motor_2r", "boat_2r", "weight", "age"]
LIVE_EXTRA = ["wind_c1", "wind_out", "wave_c1", "ex_diff", "ex_best"]
FORM = ["form", "form_missing", "setsu_pts", "setsu_n", "setsu_missing"]
PLACE_EXTRA = ["nat_2r", "loc_2r"]
# 調子の特徴量を入れる前の構成（compare_features の基準、旧 model.json と同じ）
FEATURES_BASE = {"pre": BASE, "live": BASE + LIVE_EXTRA}
FEATURES = {"pre": BASE + FORM, "live": BASE + LIVE_EXTRA + FORM}
PLACE_FEATURES = {k: v + PLACE_EXTRA for k, v in FEATURES.items()}

POINTS = {1: 10.0, 2: 8.0, 3: 6.0, 4: 4.0, 5: 2.0, 6: 1.0}   # 一般戦の着順点
FORM_ALPHA = 0.2   # 直近の調子の指数移動平均の係数
FORM_DEFAULT = sum(POINTS.values()) / 6   # form_mean が無い旧モデル用（着順点の単純平均）

ST_ALPHA = 0.1   # 平均STの指数移動平均の係数
VC_PRIOR = 50    # 場×コース1着率の平滑化（仮想レース数）


def racer_st_ema(E: pd.DataFrame) -> pd.Series:
    """各出走の「その日より前」の平均ST（指数移動平均）。未来の情報は使わない。"""
    E = E.sort_values(["date", "jcd", "rno", "waku"])
    ema: dict[int, float] = {}
    out = pd.Series(np.nan, index=E.index)
    for date, g in E.groupby("date", sort=True):
        out.loc[g.index] = [ema.get(t, np.nan) for t in g["toban"]]
        ok = g[g["st_flag"].isna() & g["st"].notna() & (g["st"] >= 0)]
        for t, st in zip(ok["toban"], ok["st"]):
            ema[t] = st if t not in ema else (1 - ST_ALPHA) * ema[t] + ST_ALPHA * st
    return out, ema


# ------------------------------------------------------------ 調子（form・setsu）
def finish_points(E: pd.DataFrame) -> pd.Series:
    """成績の着順コードから着順点。1〜6着（コード 01〜06）以外は NaN（数えない）"""
    f = pd.to_numeric(E["finish"], errors="coerce")
    ok = E["finish_code"].astype("string").str.fullmatch(r"0?[1-6]").fillna(False).astype(bool)
    return f.where(ok).map(POINTS)


def form_ema(E: pd.DataFrame):
    """各出走の「その日より前」の着順点の指数平均と、最終日までを反映した選手ごとの値。"""
    E = E.assign(_pts=finish_points(E)).sort_values(["date", "jcd", "rno", "waku"])
    ema: dict[int, float] = {}
    out = pd.Series(np.nan, index=E.index)
    for _, g in E.groupby("date", sort=True):
        out.loc[g.index] = [ema.get(t, np.nan) for t in g["toban"]]
        ok = g[g["_pts"].notna()]
        for t, p in zip(ok["toban"], ok["_pts"]):
            ema[t] = p if t not in ema else (1 - FORM_ALPHA) * ema[t] + FORM_ALPHA * p
    return out, ema


def update_form_ema(ema: dict, rows) -> dict:
    """当日分の成績で直近の調子を更新（毎日の自動処理用）。
    rows: (jcd, rno, waku, toban, finish_code, finish)。学習時と同じくレース順に反映する"""
    for _, _, _, t, code, fin in sorted(rows, key=lambda r: (r[0], r[1], r[2])):
        if not re.fullmatch(r"0?[1-6]", str(code or "")) or fin not in POINTS:
            continue
        t = str(t)
        p = POINTS[fin]
        ema[t] = p if t not in ema else round((1 - FORM_ALPHA) * ema[t] + FORM_ALPHA * p, 4)
    return ema


def setsu_stats(codes) -> tuple[float | None, int]:
    """今節成績の着順の並び（番組表の「今節成績」欄や出走表の今節の着順。全角でもよい）から
    (平均着順点, 有効出走数)。1〜6 以外（F・L・K・S・転 など）は数えない。出走なしは (None, 0)"""
    pts = [POINTS[int(c)] for c in unicodedata.normalize("NFKC", "".join(codes or "")) if c in "123456"]
    return (sum(pts) / len(pts) if pts else None), len(pts)


def setsu_form(E: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """（番組表の今節成績が無いデータ用）同じ場・同じ節タイトルの「前日まで」の平均着順点と出走数。
    compare_features.py で比較に使った定義。"""
    pts = finish_points(E)
    d = E.assign(_pts=pts.fillna(0.0), _n=pts.notna().astype(float))
    day = (d.groupby(["toban", "jcd", "title", "date"])[["_pts", "_n"]].sum().reset_index()
           .sort_values(["toban", "jcd", "title", "date"]))
    g = day.groupby(["toban", "jcd", "title"])
    day["prev_date"] = g["date"].shift(1)
    # 節の区切り: 前に走った日から7日を超えて空いたら別の節（同じタイトルの翌年の開催など）
    gap = (pd.to_datetime(day["date"]) - pd.to_datetime(day["prev_date"])).dt.days
    day["block"] = (gap.isna() | (gap > 7)).astype(int).groupby(
        [day["toban"], day["jcd"], day["title"]]).cumsum()
    gb = day.groupby(["toban", "jcd", "title", "block"])
    day["cum_pts"] = gb["_pts"].cumsum() - day["_pts"]
    day["cum_n"] = gb["_n"].cumsum() - day["_n"]
    m = E[["toban", "jcd", "title", "date"]].merge(
        day[["toban", "jcd", "title", "date", "cum_pts", "cum_n"]], how="left",
        on=["toban", "jcd", "title", "date"])
    n = pd.Series(m["cum_n"].to_numpy(), index=E.index).fillna(0.0)
    p = pd.Series(m["cum_pts"].to_numpy(), index=E.index)
    return (p / n.where(n > 0)), n


def update_st_ema(ema: dict, rows) -> dict:
    """当日分の成績で平均STを更新（毎日の自動処理用）。rows: (toban, st, st_flag)"""
    for t, st, flag in rows:
        if flag or st is None or st < 0:
            continue
        t = str(t)
        ema[t] = st if t not in ema else round((1 - ST_ALPHA) * ema[t] + ST_ALPHA * st, 4)
    return ema


def venue_course_table(E: pd.DataFrame, course_col: str) -> dict:
    """{"jcd-course": 平滑化した1着率}"""
    d = E[E["finish_code"].str[0] != "K"].copy()
    d["c"] = d[course_col]
    d = d[d["c"].between(1, 6)]
    d["win"] = (d["finish"] == 1).astype(float)
    glob = d.groupby("c")["win"].mean()
    g = d.groupby(["jcd", "c"])["win"].agg(["sum", "count"])
    out = {}
    for (j, c), r in g.iterrows():
        out[f"{int(j)}-{int(c)}"] = float((r["sum"] + VC_PRIOR * glob[c]) / (r["count"] + VC_PRIOR))
    for c, v in glob.items():
        out[f"0-{int(c)}"] = float(v)
    return out


def _logit(p):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p))


def raw_features(df: pd.DataFrame, kind: str, vc: dict, st_mean: float,
                 features: list | None = None, form_mean: float | None = None) -> pd.DataFrame:
    """df: 1艇1行。必要な列: jcd, race_key, waku, course(live), nat_win, loc_win, loc_2r,
    cls, avg_st, motor_2r, boat_2r, weight, age, wind, wave, exhibition
    （調子の特徴量を使う時は form, setsu_pts, setsu_n。無い列は「不明」として扱う）
    features: 返す列（既定は FEATURES[kind]）。旧モデルはその features を渡す"""
    feats = list(features) if features is not None else FEATURES[kind]
    X = pd.DataFrame(index=df.index)
    c = (df["course"] if kind == "live" else df["waku"]).fillna(df["waku"]).astype(int)
    for k in range(2, 7):
        X[f"c{k}"] = (c == k).astype(float)
    X["vc"] = [_logit(vc.get(f"{j}-{cc}", vc.get(f"0-{cc}", 0.17))) for j, cc in zip(df["jcd"], c)]
    X["nat_win"] = df["nat_win"].fillna(0)
    miss = (df["loc_win"].fillna(0) == 0) & (df["loc_2r"].fillna(0) == 0)
    X["loc_win"] = np.where(miss, X["nat_win"], df["loc_win"].fillna(0))
    X["loc_missing"] = miss.astype(float)
    for k in ("A1", "A2", "B2"):
        X[k] = (df["cls"] == k).astype(float)
    X["st_missing"] = df["avg_st"].isna().astype(float)
    X["avg_st"] = -(df["avg_st"].fillna(st_mean))  # 速い（小さい）ほど大きく
    X["motor_2r"] = df["motor_2r"].fillna(df["motor_2r"].mean())
    X["boat_2r"] = df["boat_2r"].fillna(df["boat_2r"].mean())
    X["weight"] = df["weight"].fillna(52)
    X["age"] = df["age"].fillna(35)
    if kind == "live":
        wind = df["wind"].fillna(0)
        wave = df["wave"].fillna(0)
        X["wind_c1"] = wind * (c == 1)
        X["wind_out"] = wind * (c >= 4)
        X["wave_c1"] = wave * (c == 1)
        ex = df["exhibition"].where(df["exhibition"].between(6.0, 8.0))
        mean = ex.groupby(df["race_key"]).transform("mean")
        X["ex_diff"] = (-(ex - mean)).fillna(0)
        best = ex.groupby(df["race_key"]).transform("min")
        X["ex_best"] = ((ex == best) & ex.notna()).astype(float)
    if any(f in FORM for f in feats):
        fm = FORM_DEFAULT if form_mean is None else form_mean
        nan = pd.Series(np.nan, index=df.index)
        form = pd.to_numeric(df["form"], errors="coerce") if "form" in df else nan
        sp = pd.to_numeric(df["setsu_pts"], errors="coerce") if "setsu_pts" in df else nan
        sn = pd.to_numeric(df["setsu_n"], errors="coerce") if "setsu_n" in df else nan
        X["form_missing"] = form.isna().astype(float)
        X["form"] = form.fillna(fm).astype(float)
        X["setsu_missing"] = sp.isna().astype(float)
        X["setsu_pts"] = sp.fillna(fm).astype(float)
        X["setsu_n"] = sn.fillna(0.0).astype(float)
    if any(f in PLACE_EXTRA for f in feats):
        nan = pd.Series(np.nan, index=df.index)
        n2 = (pd.to_numeric(df["nat_2r"], errors="coerce") if "nat_2r" in df else nan).fillna(0.0)
        l2 = (pd.to_numeric(df["loc_2r"], errors="coerce") if "loc_2r" in df else nan).fillna(0.0)
        X["nat_2r"] = n2.astype(float)
        X["loc_2r"] = np.where(miss, X["nat_2r"], l2).astype(float)
    return X[feats]
