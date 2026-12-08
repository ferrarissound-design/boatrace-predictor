"""直近の調子（form）と今節の調子（setsu）のテスト。
番組表・出走表は 2026-12-08 の公式の実物から切り出したもの（tests/fixtures）を使い、公式サイトにはアクセスしない。"""
import copy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from conftest import DATE, at, before, boat, program, results

from boatrace import daily, live, predict
from boatrace.features import (FEATURES, FEATURES_BASE, FORM, POINTS, finish_points, form_ema,
                               raw_features, setsu_form, setsu_stats, update_form_ema)
from boatrace.parse import parse_b

FIX = Path(__file__).parent / "fixtures"


def fixture(name):
    return (FIX / name).read_text(encoding="utf-8")


# ------------------------------------------------------------- 今節成績
def test_setsu_stats():
    assert setsu_stats("565") == (pytest.approx((2 + 1 + 2) / 3), 3)
    assert setsu_stats("S53 6") == (pytest.approx((2 + 6 + 1) / 3), 3)     # S（転覆など）は数えない
    assert setsu_stats(["１", "Ｆ", "２"]) == (pytest.approx(9.0), 2)       # 全角も同じ
    assert setsu_stats("") == (None, 0)
    assert setsu_stats("FLK") == (None, 0)


def test_program_setsu_from_real_file():
    _, E = parse_b(fixture("b261208_18_22.txt"), "2026-12-08")
    me = {(e["jcd"], e["rno"], e["toban"]): e for e in E}
    e = me[(22, 5, 4410)]                         # 今節成績 "115 4F4"
    assert e["setsu_codes"] == "1154F4"
    assert e["setsu_n"] == 5 and e["setsu_pts"] == pytest.approx((10 + 10 + 2 + 4 + 4) / 5)
    e = me[(18, 4, 4980)]                         # "42S 3 346"（S は数えない）
    assert e["setsu_n"] == 6


@pytest.mark.parametrize("jcd,rno", [(22, 5), (18, 4)])
def test_program_and_racelist_agree(jcd, rno):
    """番組表（B）の今節成績と、出走表ページの今節の着順（予想日より前の分）が同じ値になる"""
    _, E = parse_b(fixture("b261208_18_22.txt"), "2026-12-08")
    card = live.parse_racelist(fixture(f"racelist_{jcd}_{rno}.html"), "2026-12-08")
    assert len(card) == 6
    for w, c in card.items():
        e = next(x for x in E if (x["jcd"], x["rno"], x["waku"]) == (jcd, rno, w))
        assert c["toban"] == e["toban"]
        assert c["setsu_n"] == e["setsu_n"]
        assert c["setsu_pts"] == pytest.approx(e["setsu_pts"])


def test_racelist_excludes_results_of_the_day():
    """出走表には当日に終わったレースの着順も載る。予想日より前の分だけを数える"""
    s = fixture("racelist_22_5.html")
    with_today = live.parse_racelist(s)[3]       # 4792 は 12/8 にも1走している
    before_day = live.parse_racelist(s, "2026-12-08")[3]
    assert with_today["setsu_n"] == before_day["setsu_n"] + 1
    assert before_day["setsu_codes"] == "351554"


def test_setsu_from_program_matches_title_definition():
    """学習時の定義（同じ場・同じ節タイトルの前日までの成績）と、番組表の今節成績の計算が同じ"""
    rows = []
    fins = {"2026-12-06": [1, 3], "2026-12-07": [6]}
    for d, fs in fins.items():
        for i, f in enumerate(fs):
            rows.append(dict(date=d, jcd=7, rno=i + 1, waku=1, toban=4000, title="t",
                             finish=f, finish_code=f"{f:02d}"))
    rows.append(dict(date="2026-12-08", jcd=7, rno=1, waku=1, toban=4000, title="t",
                     finish=None, finish_code=""))
    E = pd.DataFrame(rows)
    p, n = setsu_form(E)
    assert (p.iloc[-1], n.iloc[-1]) == (pytest.approx(setsu_stats("136")[0]), setsu_stats("136")[1])


# ------------------------------------------------------------- 直近の調子
def _history():
    rng = np.random.default_rng(1)
    rows = []
    for d in pd.date_range("2026-11-01", periods=8):
        for rno in (1, 2):
            order = rng.permutation(6) + 1
            for w in range(1, 7):
                f = int(order[w - 1])
                code = "F" if (w == 3 and rno == 2) else f"{f:02d}"
                rows.append(dict(date=str(d.date()), jcd=4, rno=rno, waku=w, toban=4000 + w,
                                 finish=None if code == "F" else f, finish_code=code))
    return pd.DataFrame(rows)


def test_finish_points_ignore_special_codes():
    E = pd.DataFrame(dict(finish=[1, 6, None, 2], finish_code=["01", "06", "F", "K0"]))
    pts = finish_points(E)
    assert pts.tolist()[:2] == [10.0, 1.0] and pts.iloc[2:].isna().all()


def test_form_ema_uses_previous_days_only_and_matches_daily_update():
    E = _history()
    s, final = form_ema(E)
    first = E["date"].min()
    assert s[E["date"] == first].isna().all()       # 初日は何も分からない
    # 学習時の最終値と、毎日の自動処理と同じ更新を1日ずつ当てた値が同じ
    ema = {}
    for d, g in E.groupby("date"):
        update_form_ema(ema, list(zip(g["jcd"], g["rno"], g["waku"], g["toban"],
                                      g["finish_code"], g["finish"].astype(object))))
        nxt = E[E["date"] > d]["date"].min()
        if isinstance(nxt, str):
            got = s[(E["date"] == nxt) & (E["toban"] == 4001)].iloc[0]
            assert ema["4001"] == pytest.approx(got, abs=1e-3)
    assert {int(k): v for k, v in ema.items()} == pytest.approx(final, abs=1e-3)


# ------------------------------------------------------------- 特徴量・モデル
def frame(**cols):
    df = pd.DataFrame([dict(jcd=4, race_key="r", waku=w, nat_win=5.0, loc_win=5.0, loc_2r=30.0, cls="B1",
                            avg_st=0.15, motor_2r=35.0, boat_2r=33.0, weight=52, age=30) for w in range(1, 7)])
    for k, v in cols.items():
        df[k] = v
    return df


def test_raw_features_old_and_new():
    df = frame()
    old = raw_features(df, "pre", {}, 0.15, features=FEATURES_BASE["pre"])
    assert list(old.columns) == FEATURES_BASE["pre"]
    new = raw_features(df, "pre", {}, 0.15, form_mean=5.5)          # 調子の列が無い → 不明
    assert list(new.columns) == FEATURES["pre"]
    assert (new["form_missing"] == 1).all() and (new["setsu_missing"] == 1).all()
    assert (new["form"] == 5.5).all() and (new["setsu_n"] == 0).all()
    df = frame(form=[8.0, None, 5, 5, 5, 5], setsu_pts=[None, 9.0, 5, 5, 5, 5], setsu_n=[0, 2, 3, 3, 3, 3])
    df = df.assign(course=df["waku"], wind=1.0, wave=1.0, exhibition=6.8)
    x = raw_features(df, "live", {}, 0.15, form_mean=5.5)
    assert x["form"].tolist()[:2] == [8.0, 5.5] and x["form_missing"].tolist()[:2] == [0, 1]
    assert x["setsu_pts"].tolist()[:2] == [5.5, 9.0] and x["setsu_missing"].tolist()[:2] == [1, 0]


def form_model(data: Path, w_form=1.0, w_setsu=1.0):
    """調子の特徴量の重みを決めた新形式のモデル"""
    old_model(data)
    m = json.loads((data / "model.json").read_text())
    m["form_mean"] = 5.0
    for mdl in m["models"].values():
        for f in FORM:
            if f not in mdl["features"]:
                mdl["features"].append(f)
            mdl["weights"][f] = dict(label=f, w={"form": w_form, "setsu_pts": w_setsu}.get(f, 0.0),
                                     mean=5.0, sd=2.0, w_raw=0.0)
    (data / "model.json").write_text(json.dumps(m))


def old_model(data: Path):
    """調子の特徴量を使わない旧形式のモデル（places なし）"""
    m = json.loads((data / "model.json").read_text())
    m.pop("form_mean", None)
    for mdl in m["models"].values():
        mdl["features"] = [f for f in mdl["features"] if f not in FORM]
        for f in FORM:
            mdl["weights"].pop(f, None)
    (data / "model.json").write_text(json.dumps(m))
    (data / "places_model.json").unlink(missing_ok=True)


def test_predictor_old_model_ignores_form(env):
    old_model(env.data)
    pred = predict.Predictor()
    assert not pred.uses_form
    boats = [boat(w) for w in range(1, 7)]
    a = pred.race(boats, 4, "pre")["p"]
    for b in boats:
        b.update(setsu_pts=10.0 if b["waku"] == 6 else 1.0, setsu_n=4)
    assert pred.race(boats, 4, "pre")["p"] == a     # 旧モデルは今節成績を見ない


def test_predictor_new_model_uses_form_and_setsu(env):
    form_model(env.data)
    (env.data / "racer_form.json").write_text(json.dumps(dict(as_of="2026-12-05", ema={"4006": 10.0})))
    pred = predict.Predictor()
    assert pred.uses_form
    boats = [boat(w) for w in range(1, 7)]
    base = pred.race(boats, 4, "pre")
    for b in boats:
        b.update(setsu_pts=1.0, setsu_n=3)
    boats[5]["setsu_pts"] = 10.0
    res = pred.race(boats, 4, "pre")
    assert res["p"][5] > base["p"][5]
    assert {"直近の調子", "今節の調子"} <= {r["f"] for r in res["reasons"][6]}
    assert abs(sum(res["p"]) - 1) < 1e-3
    # 直近の調子の値が違えば確率も変わる（racer_form.json を読んでいる）
    (env.data / "racer_form.json").write_text(json.dumps(dict(as_of="2026-12-05", ema={"4006": 1.0})))
    assert predict.Predictor().race(boats, 4, "pre")["p"][5] < res["p"][5]


def test_new_model_requires_racer_form(env):
    form_model(env.data)
    (env.data / "racer_form.json").unlink()
    with pytest.raises(FileNotFoundError):
        predict.Predictor()


# ------------------------------------------------------------- 毎日の処理
def races_of(T):
    return [r for v in T["venues"] for r in v["races"]]


def test_morning_keeps_setsu_from_program(env):
    races, entries = program()
    for e in entries:
        e.update(setsu_codes="12", setsu_pts=9.0, setsu_n=2)
    env.program = (races, entries)
    T = daily.run(at("07:00"))
    b = races_of(T)[0]["boats"][0]
    assert (b["setsu_pts"], b["setsu_n"]) == (9.0, 2)


def test_substitute_takes_setsu_from_racelist(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before(subs={3: 5999})
    card = {w: dict(boat(w), scratched=False, setsu_codes="", setsu_pts=None, setsu_n=0) for w in range(1, 7)}
    card[3].update(toban=5999, name="交代", setsu_codes="11", setsu_pts=10.0, setsu_n=2)
    env.racelist[(4, 1)] = card
    daily.run(at("09:40"))
    b = races_of(env.today())[0]["boats"][2]
    assert b["toban"] == 5999 and (b["setsu_pts"], b["setsu_n"]) == (10.0, 2)


def test_backfill_setsu_for_today_made_by_old_code(env):
    races, entries = program()
    for e in entries:
        e.update(setsu_codes="1", setsu_pts=10.0, setsu_n=1)
    env.program = (races, entries)
    daily.run(at("07:00"))
    T = env.today()
    for r in races_of(T):  # 今節成績の項目が無い（旧コードで作った）today.json
        for b in r["boats"]:
            b.pop("setsu_pts"), b.pop("setsu_n")
    daily.jsave(env.data / "today.json", T)
    T = daily.run(at("07:30"))
    assert all(b["setsu_n"] == 1 for r in races_of(T) for b in r["boats"])
    assert daily.errors == []


def test_settle_updates_racer_form_once(env):
    (env.data / "racer_form.json").write_text(json.dumps(dict(as_of="2026-12-05", ema={"4001": 5.0})))
    daily.run(at("07:00"))
    env.k_text = "K"
    env.results = results(order=(1, 2, 3))      # 3レースとも 1号艇が1着
    daily.run(at("07:00", "2026-12-07"))
    f = json.loads((env.data / "racer_form.json").read_text())
    assert f["as_of"] == DATE
    v = 5.0
    for _ in range(3):
        v = 0.8 * v + 0.2 * POINTS[1]
    assert f["ema"]["4001"] == pytest.approx(v, abs=1e-3)
    assert f["ema"]["4004"] == pytest.approx(POINTS[4])   # 初出走は着順点そのもの
    # 同じ日をもう一度照合しても二重に反映しない
    daily.jsave(env.data / "pending" / f"{DATE}.json", daily.compact(copy.deepcopy(env.today())) | {"date": DATE})
    daily.run(at("07:30", "2026-12-07"))
    assert json.loads((env.data / "racer_form.json").read_text())["ema"]["4001"] == f["ema"]["4001"]


# ------------------------------------------------------------- 再学習（公式サイトに取りに行かない）
def test_offline_mode_never_fetches(monkeypatch, tmp_path):
    from boatrace import http
    monkeypatch.setenv("BOATRACE_OFFLINE", "1")
    with pytest.raises(http.Offline):
        http.get("https://example.invalid/x")
    cached = tmp_path / "a.lzh"
    cached.write_bytes(b"ok")
    assert http.get("https://example.invalid/x", cache_path=cached) == b"ok"   # キャッシュは読める


def test_retrain_workflow_uses_caches_only():
    import yaml
    w = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github" / "workflows" / "retrain.yml").read_text())
    job = w["jobs"]["retrain"]
    assert job["env"]["BOATRACE_OFFLINE"] == "1"
    runs = "\n".join(s.get("run", "") for s in job["steps"])
    assert "boatrace.download" not in runs
    assert "--save-model" in runs and "boatrace.train_places" in runs
    assert "pytest" in runs and "node --test" in runs
    keys = [s["with"]["restore-keys"] for s in job["steps"] if "cache/restore" in s.get("uses", "")]
    assert keys == ["fetch-cache-", "places-v1-a-", "places-v1-b-", "places-v1-c-"]
    for f in ("model.json", "places_model.json", "racer_st.json", "racer_form.json"):
        assert f"site/data/{f}" in runs


def test_retrain_last_day_stops_at_gap(monkeypatch, tmp_path):
    import importlib.util
    from boatrace import download
    spec = importlib.util.spec_from_file_location("rc", Path(__file__).resolve().parents[1] / "scripts" / "retrain_check.py")
    rc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rc)
    monkeypatch.setattr(download, "RAW", tmp_path)
    import datetime as dt
    for d in ("2026-12-05", "2026-12-06"):
        for k in ("K", "B"):
            p = download.lzh_path(k, dt.date.fromisoformat(d))
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x")
    download.lzh_path("B", dt.date(2026, 12, 7)).write_bytes(b"x")   # 12/7 は K が無い
    assert rc.last_day("2026-12-05") == "2026-12-06"


def test_retrain_catch_up(monkeypatch, tmp_path):
    """学習データが毎日の racer_st.json より古い時: 平均STは古い方（毎日更新分）を残し、
    直近の調子はキャッシュの競走成績で1日ずつ追いつかせ、無い日で止まる"""
    import datetime as dt
    import importlib.util
    from boatrace import download, parse
    spec = importlib.util.spec_from_file_location("rc", Path(__file__).resolve().parents[1] / "scripts" / "retrain_check.py")
    rc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rc)
    monkeypatch.setattr(rc, "ROOT", tmp_path)
    monkeypatch.setenv("BOATRACE_OFFLINE", "1")   # catch_up が設定する値をテスト後に戻す
    data = tmp_path / "site" / "data"
    data.mkdir(parents=True)
    (data / "racer_st.json").write_text(json.dumps(dict(as_of="2026-12-04", ema={"1": 0.2})))
    (data / "racer_form.json").write_text(json.dumps(dict(as_of="2026-12-04", ema={"4001": 5.0})))
    old = tmp_path / "old.json"
    old.write_text(json.dumps(dict(as_of="2026-12-07", ema={"1": 0.1})))
    have = {dt.date(2026, 12, 5), dt.date(2026, 12, 6)}

    def read_text(kind, d):
        if d not in have:
            raise RuntimeError("キャッシュに無い")
        return "K"
    monkeypatch.setattr(download, "read_text", read_text)
    monkeypatch.setattr(parse, "parse_k", lambda t, d: ([], [dict(jcd=1, rno=1, waku=1, toban=4001,
                                                                    finish_code="01", finish=1)]))
    rc.catch_up(str(old))
    assert json.loads((data / "racer_st.json").read_text())["as_of"] == "2026-12-07"
    f = json.loads((data / "racer_form.json").read_text())
    assert f["as_of"] == "2026-12-06"
    assert f["ema"]["4001"] == pytest.approx(0.8 * (0.8 * 5 + 2) + 2, abs=1e-3)
