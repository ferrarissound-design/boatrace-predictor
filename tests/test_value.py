"""直前オッズと期待値重視の買い目のテスト。
オッズページは 2026-12-08 の公式の実ページから表の部分だけを切り出したもの（tests/fixtures）を使い、
公式サイトにはアクセスしない。"""
import json
from pathlib import Path

import numpy as np
import pytest

from conftest import DATE, at, before, odds_table

from boatrace import daily, http, live
from boatrace.model import VALUE_MAX, value_picks

FIX = Path(__file__).parent / "fixtures"


def page(name):
    return (FIX / f"{name}.html").read_text(encoding="utf-8")


# ------------------------------------------------------------- オッズページの読み取り
def test_parse_trifecta_real_page():
    t = live.parse_odds3t(page("odds3t_open"))
    assert len(t) == 120
    assert t["1-2-3"] == 9.9 and t["1-2-4"] == 12.6      # 1着=列、2着=行のまとまり、3着=行
    assert t["2-1-3"] == 138.3 and t["6-1-2"] == 374.3
    assert t["1-3-2"] == 9.7
    # 払戻率75%前後なら、1/オッズ の合計は 1/0.75 ≒ 1.33 になる
    assert 1.3 < sum(1 / v for v in t.values()) < 1.4


def test_parse_exacta_quinella_real_page():
    t = live.parse_odds2tf(page("odds2tf_open"))
    assert len(t["exacta"]) == 30 and len(t["quinella"]) == 15
    assert t["exacta"]["1-2"] == 4.8 and t["exacta"]["2-1"] == 26.2 and t["exacta"]["6-5"] == 581.8
    assert t["quinella"]["1-2"] == 4.0 and t["quinella"]["2-3"] == 47.4 and t["quinella"]["5-6"] == 225.1


def test_parse_win_place_real_page():
    t = live.parse_oddstf(page("oddstf_open"))
    assert t["win"] == {"1": 1.1, "2": 5.7, "3": 38.5, "4": 19.2, "5": 5.2, "6": 28.8}
    assert t["place"]["2"] == 2.1 and t["place"]["6"] == 3.2   # 複勝は下限オッズ（2.1-105.5 → 2.1）


def test_refresh_time_and_closed_page():
    assert live.parse_odds_refresh(page("oddstf_open")) == "18:58"
    assert live.parse_odds_refresh(page("oddstf_closed")) is None   # 締切時オッズ


def test_non_numeric_cells_are_skipped():
    s = page("odds3t_open").replace('<td class="oddsPoint ">9.9</td>', '<td class="oddsPoint ">欠場</td>', 1)
    t = live.parse_odds3t(s)
    assert len(t) == 119 and "1-2-3" not in t and t["1-2-4"] == 12.6
    s = page("oddstf_open").replace('<td class="oddsPoint ">5.7</td>', '<td class="oddsPoint ">-</td>', 1)
    assert "2" not in live.parse_oddstf(s)["win"]


def test_odds_fetches_three_pages(monkeypatch):
    urls = []
    pages = {"odds3t": page("odds3t_open"), "odds2tf": page("odds2tf_open"), "oddstf": page("oddstf_open")}

    def get(url, cache_path=None):
        urls.append(url)
        return pages[url.split("/")[-1].split("?")[0]].encode()
    monkeypatch.setattr(http, "get", get)
    o = live.odds("2026-12-08", 7, 12)
    assert [u.split("/")[-1] for u in urls] == [
        "odds3t?rno=12&jcd=07&hd=20261208", "odds2tf?rno=12&jcd=07&hd=20261208",
        "oddstf?rno=12&jcd=07&hd=20261208"]
    assert o["updated"] == "18:58"
    assert len(o["trifecta"]) == 120 and len(o["exacta"]) == 30 and len(o["win"]) == 6


def test_odds_after_deadline_raises_closed(monkeypatch):
    monkeypatch.setattr(http, "get", lambda url, cache_path=None: page("oddstf_closed").encode())
    with pytest.raises(live.OddsClosed):
        live.odds("2026-12-08", 3, 1)


# ------------------------------------------------------------- 一時的な 403
def test_http_retries_403_once(monkeypatch):
    seq = [(403, b""), (200, b"ok")]
    monkeypatch.setattr(http, "_curl", lambda url: seq.pop(0))
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    assert http.get("https://example.invalid/x") == b"ok"
    assert seq == []


def test_http_second_403_fails(monkeypatch):
    calls = []

    def curl(url):
        calls.append(url)
        return 403, b""
    monkeypatch.setattr(http, "_curl", curl)
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    with pytest.raises(http.Forbidden, match="403"):
        http.get("https://example.invalid/x")
    assert len(calls) == 2   # 1回だけ取り直す


# ------------------------------------------------------------- 期待値重視の買い目
P = np.array([0.5, 0.2, 0.12, 0.09, 0.06, 0.03])


def test_value_picks_ev_and_min_probability():
    odds = odds_table()
    odds["win"] = {"1": 1.5, "2": 4.0, "3": 9.0, "4": 20.0, "5": 30.0, "6": 100.0}
    v = value_picks(P, odds)
    # 単勝: 期待値 1=0.75, 2=0.8, 3=1.08, 4=1.8, 5=1.8, 6=3.0。6号艇は確率3%で最低ライン(5%)未満
    assert [x["combo"] for x in v["win"]] == ["4"]       # 同じ期待値なら確率の高い方
    assert v["win"][0]["ev"] == pytest.approx(1.8) and v["win"][0]["odds"] == 20.0
    for bt, items in v.items():
        assert len(items) <= VALUE_MAX[bt]
        assert all(x["ev"] >= 1.0 for x in items)
        assert [x["ev"] for x in items] == sorted((x["ev"] for x in items), reverse=True)
    assert all(x["p"] >= 0.008 for x in v["trifecta"])


def test_value_picks_skip_when_no_value():
    v = value_picks(P, odds_table(rate=0.1))   # どれも期待値が低い
    assert v == {bt: [] for bt in VALUE_MAX}


def test_value_picks_ignore_missing_odds():
    odds = odds_table()
    odds["trifecta"] = {}
    v = value_picks(P, odds)
    assert v["trifecta"] == [] and v["win"]


# ------------------------------------------------------------- 毎日の処理
def races_of(T):
    return [r for v in T["venues"] for r in v["races"]]


def test_live_with_odds_saves_value_picks(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before()
    env.odds[(4, 1)] = odds_table()
    daily.run(at("09:40"))
    r = races_of(env.today())[0]
    assert r["live"]
    assert len(r["pred_live"]["third_adjustment"]["prices"]) == 6
    vp = r["value_picks"]
    assert set(vp) == {"win", "place", "exacta", "quinella", "trifecta"}
    assert any(vp.values())
    assert r["pred_live"]["value_picks"] == vp
    assert r["odds_updated"] == "09:35" and r["odds_at"] < "2026-12-06T10:00"
    assert daily.errors == [] and daily.warnings == []
    c = daily.compact(env.today())["races"][0]
    assert c["value"]["win"] == [x["combo"] for x in vp["win"]]
    # 展示が出揃っていないレースのオッズは取りに行かない
    assert ("odds", 4, 2) not in env.calls


def test_odds_failure_is_warning_and_live_continues(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before()
    env.odds[(4, 1)] = RuntimeError("HTTP 403")
    daily.run(at("09:40"))
    r = races_of(env.today())[0]
    assert r["live"] and r["pred_live"]
    assert r["value_picks"] is None
    assert daily.errors == []
    assert any("オッズ" in w for w in daily.warnings)


def test_odds_failure_keeps_previous_value_picks(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before()
    env.odds[(4, 1)] = odds_table()
    daily.run(at("09:30"))
    first = races_of(env.today())[0]
    env.odds[(4, 1)] = RuntimeError("timeout")
    daily.run(at("09:50"))
    r = races_of(env.today())[0]
    assert r["value_picks"] == first["value_picks"] and r["odds_at"] == first["odds_at"]


def test_odds_fetched_after_deadline_are_not_used(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before()
    env.odds[(4, 1)] = odds_table()

    def slow():
        daily._offset += daily.dt.timedelta(minutes=3)
    env.on_odds = slow
    daily.run(at("09:58"))
    r = races_of(env.today())[0]
    assert r["pred_live"]["third_adjustment"] is None
    assert r["value_picks"] is None
    assert r["live"]                       # 締切前に取った展示情報での直前予想は残る
    assert r["live_at"] < "2026-12-06T10:00"


def test_odds_fail_limit_stops_further_requests(env):
    env.program = __import__("conftest").program(deadlines=("10:00",) * 5)
    daily.run(at("07:00"))
    for rno in range(1, 6):
        env.before[(4, rno)] = before()
        env.odds[(4, rno)] = RuntimeError("HTTP 403")
    daily.run(at("09:40"))
    assert sum(c[0] == "odds" for c in env.calls) == daily.ODDS_FAIL_LIMIT
    assert all(r["live"] for r in races_of(env.today()))


def test_hold_clears_value_picks(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before()
    env.odds[(4, 1)] = odds_table()
    daily.run(at("09:30"))
    env.before[(4, 1)] = before(subs={3: 5999})   # 選手交代、出走表は取れない
    daily.run(at("09:45"))
    r = races_of(env.today())[0]
    assert r["hold"] and r["value_picks"] is None and r["pred_live"] is None


def test_results_mark_value_hits(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before()
    env.odds[(4, 1)] = odds_table()
    daily.run(at("09:40"))
    env.pay_results = {(4, 1): dict(order="1-2-3", yen=1500, pop=4, note=None)}
    daily.run(at("10:05"))
    r = races_of(env.today())[0]
    assert set(r["result"]["hits_value"]) == {"win", "place", "exacta", "quinella", "trifecta"}


# ------------------------------------------------------------- 翌朝の照合
def test_settle_value_and_paired(env):
    combos = lambda **kw: {bt: kw.get(bt, []) for bt in ("win", "place", "exacta", "quinella", "trifecta")}
    live_c = combos(win=["1"], place=["1"], exacta=["1-2", "1-3", "2-1"], quinella=["1-2"], trifecta=["1-2-3"])
    races = [
        dict(jcd=4, rno=1, hold=False, pre=live_c, live=live_c, value=combos(win=["1"], exacta=["2-1"])),
        dict(jcd=4, rno=2, hold=False, pre=live_c, live=live_c, value=combos()),     # 全券種見送り
        dict(jcd=4, rno=3, hold=False, pre=live_c, live=live_c, value=None),          # オッズなし
    ]
    daily.jsave(env.data / "pending" / f"{DATE}.json", dict(schema=2, date=DATE, races=races))
    env.k_text = "K"
    daily.run(at("07:00", "2026-12-07"))
    d = json.loads((env.data / "history" / "2026-12.json").read_text())["days"][DATE]
    v = d["pred_value"]
    assert v["races"] == 2 and v["skip"] == 1
    assert v["bets"]["win"] == dict(points=1, hits=1, ret=150, n=1)
    assert v["bets"]["exacta"] == dict(points=1, hits=0, ret=0, n=1)
    assert v["bets"]["trifecta"]["n"] == 0
    pv = d["paired_value"]
    assert pv["races"] == 2
    assert pv["live"]["races"] == 2 and pv["live"]["bets"]["win"]["hits"] == 2
    assert pv["value"]["bets"]["win"]["points"] == 1
    assert d["pred_live"]["races"] == 3
    assert d["list"][0]["value"]["win"] == [1, 150, 1]


def test_settle_value_excluded_for_held_race(env):
    c = {bt: [] for bt in ("win", "place", "exacta", "quinella", "trifecta")}
    c["win"] = ["1"]
    daily.jsave(env.data / "pending" / f"{DATE}.json", dict(schema=2, date=DATE, races=[
        dict(jcd=4, rno=1, hold=True, pre=c, live=c, value=c)]))
    env.k_text = "K"
    daily.run(at("07:00", "2026-12-07"))
    d = json.loads((env.data / "history" / "2026-12.json").read_text())["days"][DATE]
    assert d["pred_value"]["races"] == 0 and d["paired_value"]["races"] == 0


def test_live_attaches_odds_to_hit_picks_and_settles_vp_details(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before()
    env.odds[(4, 1)] = odds_table()
    env.before[(4, 2)] = before()
    env.odds[(4, 2)] = odds_table(rate=0.1)  # 全券種見送り
    daily.run(at("09:55"))
    r1 = races_of(env.today())[0]
    # 的中重視の買い目にもその時点のオッズが添えられる
    assert all("odds" in x for x in r1["picks"]["trifecta"])
    assert len(r1["pred_live"]["shortlist"]) == 3
    # 翌日に移って照合すると、取得リードタイム（odds_min）と買い目ごとの詳細（vp）が残る
    env.b_text = None
    env.k_text = "K"
    daily.run(at("07:00", "2026-12-07"))
    d = json.loads((env.data / "history" / "2026-12.json").read_text())["days"][DATE]
    by_r = {x["r"]: x for x in d["list"]}
    assert by_r[1]["odds_min"] == 5.0        # 10:00 締切に対し 09:55 取得
    assert by_r[1]["vp"]["win"][0][4] == 150 and by_r[1]["vp"]["win"][0][5] == 1
    assert by_r[2]["vp"] == {}               # オッズ取得済みで全見送りは空辞書
    assert "vp" not in by_r[3]               # オッズ未取得のレースには付かない


def test_third_odds_preserve_pairs_and_scratches():
    from boatrace.model import harville, picks
    from boatrace.predict import adjust_third

    p = np.array([0.5, 0.25, 0., 0.12, 0.08, 0.05])
    markets = harville(p)
    base = dict(picks=picks(p, markets), markets=(markets, p))
    prices = {x["combo"]: 30. for x in base["picks"]["trifecta"]}
    for bad in (None, 0, float("nan"), float("inf")):
        assert adjust_third(base, {**prices, "1-2-4": bad}) is base
    assert adjust_third(base, {}) is base
    new = adjust_third(base, prices)
    tri = new["markets"][0][2]
    assert tri != markets[2]
    assert sum(tri.values()) == pytest.approx(1)
    assert all(prob == 0 for k, prob in tri.items() if 2 in k)
    for pair, prob in markets[0].items():
        assert sum(v for k, v in tri.items() if k[:2] == pair) == pytest.approx(prob)
    for bt in ("win", "place", "exacta", "quinella"):
        assert new["picks"][bt] == base["picks"][bt]
    assert new["picks"]["trifecta"] != base["picks"]["trifecta"]


def test_shortlist_keeps_original_order_and_requires_all_odds():
    from boatrace.model import shortlist_three
    items = [dict(combo="1-" + tail, p=0.1 - i * 0.01, odds=o)
             for i, (tail, o) in enumerate(zip(["2-3", "2-4", "2-5", "2-6", "3-2", "3-4"],
                                              [50, 10, 7, 6, 60, 70]))]
    assert shortlist_three(items) == ["1-2-4", "1-2-5", "1-2-6"]
    assert items[0]["combo"] == "1-2-3"
    assert not shortlist_three(items[:5])
    for bad in (None, 0, float("nan")):
        items[0]["odds"] = bad
        assert not shortlist_three(items)
