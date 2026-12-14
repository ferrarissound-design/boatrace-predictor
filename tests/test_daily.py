"""毎日の自動処理（boatrace.daily）のテスト。"""
import json

from conftest import DATE, at, before, boat, program, results

from boatrace import daily


def races_of(T):
    return [r for v in T["venues"] for r in v["races"]]


def psum(p):
    return sum(p)


# ------------------------------------------------------------- 番組表の取得
def test_normal_program(env):
    T = daily.run(at("07:00"))
    assert T["status"] == "ok"
    assert len(races_of(T)) == 3
    assert T["fetched_at"] == T["attempted_at"]
    for r in races_of(T):
        assert r["pred_pre"]["picks"]["trifecta"]
        assert r["pred_pre"]["model"]
        assert abs(psum(r["pred_pre"]["p"]) - 1) < 0.01
        assert abs(psum([b["p"] for b in r["boats"]]) - 1) < 0.01
    assert daily.errors == []


def test_first_fetch_fails_then_recovers(env):
    env.b_text = RuntimeError("HTTP 503")
    T = daily.run(at("07:00"))
    assert T["status"] == "fetch_error"
    assert T["venues"] == []
    assert not T.get("no_races")
    assert "fetched_at" not in T or T["fetched_at"] is None
    assert daily.errors  # Actions を失敗にする
    # 同じ日の次の実行で取り直す
    env.b_text = "B"
    T = daily.run(at("07:30"))
    assert T["status"] == "ok"
    assert len(races_of(T)) == 3
    assert daily.errors == []


def test_program_not_published_yet(env):
    env.b_text = None  # 404
    T = daily.run(at("06:10"))
    assert T["status"] == "waiting"
    assert daily.errors == []          # 朝早くは失敗にしない
    assert daily.warnings
    T = daily.run(at("08:30"))
    assert T["status"] == "waiting"
    assert daily.errors                # 8時を過ぎても無いのは異常
    env.b_text = "B"
    assert daily.run(at("09:00"))["status"] == "ok"


def test_waiting_not_mistaken_for_no_races(env):
    """朝早くは払戻金一覧もまだ空のことがある。開催なしと決めつけない"""
    env.b_text = None
    env.pay_grades = {}
    T = daily.run(at("06:10"))
    assert T["status"] == "waiting"
    assert not T["no_races"]


def test_no_races(env):
    env.b_text = None
    env.pay_grades = {}
    T = daily.run(at("11:00"))
    assert T["status"] == "no_races"
    assert T["no_races"]
    assert daily.errors == []          # 開催なしは失敗にしない
    # 開催なしでも次の実行で確かめ直す（番組表を取りに行く）
    env.calls.clear()
    daily.run(at("11:30"))
    assert ("read", "B", DATE) in env.calls


def test_network_error_on_pay_page_is_not_no_races(env):
    env.b_text = None
    env.pay_error = RuntimeError("timeout")
    T = daily.run(at("11:00"))
    assert T["status"] == "waiting"


def test_parse_error(env):
    env.program = ValueError("想定外の形式")
    T = daily.run(at("07:00"))
    assert T["status"] == "parse_error"
    assert daily.errors
    env.program = program()
    assert daily.run(at("07:30"))["status"] == "ok"


def test_failure_keeps_previous_data(env):
    """前日のデータは空で上書きせず、「前回のデータ」として残す。照合待ちは1回だけ作る"""
    daily.run(at("07:00", "2026-12-05"))
    env.b_text = RuntimeError("HTTP 500")
    T = daily.run(at("06:10"))
    assert T["status"] == "fetch_error"
    assert T["stale"] and T["date"] == "2026-12-05" and T["target_date"] == DATE
    assert len(races_of(T)) == 3
    pend = env.data / "pending" / "2026-12-05.json"
    assert pend.exists()
    pend.unlink()  # 照合済みのつもり
    daily.run(at("06:40"))
    assert not pend.exists()  # 2回目は作り直さない
    env.b_text = "B"
    T = daily.run(at("07:10"))
    assert T["status"] == "ok" and not T["stale"] and T["date"] == DATE


def test_good_data_not_overwritten_by_later_failure(env):
    daily.run(at("07:00"))
    env.b_text = RuntimeError("HTTP 500")   # 取れている日は取り直さないので影響しない
    T = daily.run(at("07:30"))
    assert T["status"] == "ok"
    assert len(races_of(T)) == 3


# ------------------------------------------------------------- 直前予想
def test_live_keeps_morning_prediction(env):
    daily.run(at("07:00"))
    pre = races_of(env.today())[0]["pred_pre"]
    env.before[(4, 1)] = before()
    daily.run(at("09:40"))
    r = races_of(env.today())[0]
    assert r["live"] and r["pred_live"]
    assert r["pred_pre"] == pre                       # 朝の予想は上書きしない
    assert r["pred_live"]["exhibition"]["1"]["exhibition"] == 6.81   # 使った展示情報も残す
    assert r["pred_live"]["weather"]["wind"] == 2.0
    assert r["pred_live"]["model"] == pre["model"]
    assert r["pred_live"]["at"] < "2026-12-06T10:00"   # 締切前に作った予想
    assert abs(psum(r["pred_live"]["p"]) - 1) < 0.01
    c = daily.compact(env.today())["races"][0]
    assert c["pre"]["trifecta"] == [x["combo"] for x in pre["picks"]["trifecta"]]
    assert c["live"]["trifecta"] == [x["combo"] for x in r["pred_live"]["picks"]["trifecta"]]


def test_no_update_after_deadline(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before()
    env.calls.clear()
    T = daily.run(at("10:01"))
    assert ("before", 4, 1) not in env.calls
    assert not races_of(T)[0]["live"]


def test_info_fetched_after_deadline_is_discarded(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before()

    def slow():  # 取得に時間がかかり、取れた時には締切を過ぎていた
        daily._offset += daily.dt.timedelta(minutes=3)
    env.on_before = slow
    T = daily.run(at("09:58"))
    assert not races_of(T)[0]["live"]
    assert races_of(T)[0]["pred_live"] is None


def test_scratched_boat(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before(scratched=(1,))
    T = daily.run(at("09:40"))
    r = races_of(T)[0]
    assert r["live"]
    assert r["boats"][0]["scratched"] and r["boats"][0]["p"] == 0
    assert abs(psum([b["p"] for b in r["boats"]]) - 1) < 0.01
    assert all("1" not in p["combo"].split("-") for p in r["picks"]["trifecta"])


def test_scratch_after_live_is_detected(env):
    """直前予想を出した後の欠場も、締切前なら次の実行で気づいて作り直す"""
    daily.run(at("07:00"))
    env.before[(4, 1)] = before()
    daily.run(at("09:25"))
    env.before[(4, 1)] = before(scratched=(2,))
    T = daily.run(at("09:55"))
    r = races_of(T)[0]
    assert r["boats"][1]["scratched"] and r["pred_live"]["p"][1] == 0


def test_substitution_recomputed_with_new_racer(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before(subs={3: 5999})
    card = {w: dict(boat(w), scratched=False) for w in range(1, 7)}
    card[3] = dict(boat(3, toban=5999, cls="A1", win=7.5), scratched=False, name="交代選手")
    card[3]["motor_no"] = 77
    env.racelist[(4, 1)] = card
    T = daily.run(at("09:40"))
    r = races_of(T)[0]
    b3 = r["boats"][2]
    assert r["live"] and not r["hold"]
    assert b3["toban"] == 5999 and b3["cls"] == "A1" and b3["name"] == "交代選手"
    assert b3["motor_no"] == 77
    assert b3["sub"]["from_toban"] == 4003
    assert r["pred_pre"]["p"] != r["pred_live"]["p"]


def test_substitution_info_unavailable_holds_race(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before(subs={3: 5999})
    # 出走表の取得に失敗
    T = daily.run(at("09:40"))
    r = races_of(T)[0]
    assert r["hold"] and r["hold"]["reason"] == daily.HOLD_MSG
    assert not r["live"] and r["pred_live"] is None
    assert r["boats"][2]["toban"] == 4003   # 元の選手のデータで直前予想は出さない
    # 次の実行で取れたら予想を再開
    card = {w: dict(boat(w), scratched=False) for w in range(1, 7)}
    card[3] = dict(boat(3, toban=5999), scratched=False)
    env.racelist[(4, 1)] = card
    T = daily.run(at("09:50"))
    r = races_of(T)[0]
    assert not r["hold"] and r["live"]


def test_substitution_missing_fields_holds_race(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before(subs={3: 5999})
    card = {w: dict(boat(w), scratched=False) for w in range(1, 7)}
    card[3] = dict(boat(3, toban=5999), scratched=False, nat_win=None)
    env.racelist[(4, 1)] = card
    r = races_of(daily.run(at("09:40")))[0]
    assert r["hold"]


# ------------------------------------------------------------- 照合・成績
def run_day_and_settle(env, live_races=(1,), hold_races=()):
    daily.run(at("07:00"))
    for rno, t in ((1, "09:40"), (2, "10:10"), (3, "10:40")):
        if rno in live_races:
            env.before[(4, rno)] = before()
        if rno in hold_races:
            env.before[(4, rno)] = before(subs={3: 5999})
        daily.run(at(t))
    env.k_text = "K"
    daily.run(at("07:00", "2026-12-07"))
    H = json.loads((env.data / "history" / "2026-12.json").read_text())
    return H["days"][DATE]


def test_settle_pre_and_live_separately(env):
    d = run_day_and_settle(env, live_races=(1, 2))
    assert d["schema"] == 2
    assert d["races"] == 3
    assert d["pred_pre"]["races"] == 3
    assert d["pred_live"]["races"] == 2
    assert d["paired"]["races"] == 2
    assert d["waku1"]["races"] == 3 and d["waku1"]["hits"] == 3
    assert d["bets"]["win"]["points"] == 3


def test_settle_excludes_held_race_from_live(env):
    d = run_day_and_settle(env, live_races=(1,), hold_races=(2,))
    assert d["hold"] == 1
    assert d["pred_live"]["races"] == 1
    assert d["pred_pre"]["races"] == 3


def test_settle_no_double_count(env, monkeypatch):
    # 照合待ちを手で組み替えるため、監査記録のない旧データで確認する。
    monkeypatch.setattr(daily.audit, "append", lambda *_: (None, []))
    run_day_and_settle(env)
    p = env.data / "history" / "2026-12.json"
    st1 = json.loads((env.data / "racer_st.json").read_text())
    # 同じ日の照合待ちがもう一度出てきても上書きになり、二重計上しない
    picks = dict(win=["1"], place=["1"], exacta=["1-2"], quinella=["1-2"], trifecta=["1-2-3"])
    dup = dict(jcd=4, rno=1, hold=False, pre=picks, live=None)
    daily.jsave(env.data / "pending" / f"{DATE}.json", dict(schema=2, date=DATE, races=[dup, dup]))
    daily.run(at("07:30", "2026-12-07"))
    again = json.loads(p.read_text())
    assert list(again["days"]) == [DATE]
    assert again["days"][DATE]["races"] == 1        # 重複したレースは1回だけ
    st2 = json.loads((env.data / "racer_st.json").read_text())
    assert st1 == st2                                # 平均STは2回反映しない


def test_refund_returns_100_yen(env):
    env.results = results(refund_waku=1, order=(2, 3, 4))
    d = run_day_and_settle(env, live_races=())
    # 1号艇の単勝（返還）は100円戻り
    assert d["waku1"]["ret"] == 300 and d["waku1"]["hits"] == 0


# ------------------------------------------------------------- 互換性
def old_today():
    """変更前の形式の today.json（朝・直前を分けていない）"""
    T = dict(date=DATE, updated_at="2026-12-06T07:00:00+09:00", no_races=False, venues=[])
    v = dict(jcd=4, name="平和島", title="テスト杯", day=1, grade="一般", races=[])
    for rno, dl, lv in ((1, "10:00", True), (2, "10:30", False)):
        boats = [dict(boat(w), p=[0.5, 0.2, 0.1, 0.1, 0.05, 0.05][w - 1], reasons=[]) for w in range(1, 7)]
        picks = dict(win=[dict(combo="1", p=0.5)], place=[dict(combo="1", p=0.7)],
                     exacta=[dict(combo="1-2", p=0.2)], quinella=[dict(combo="1-2", p=0.25)],
                     trifecta=[dict(combo="1-2-3", p=0.1, band="本命")])
        v["races"].append(dict(rno=rno, deadline=dl, race_name="予選", distance=1800, fixed_course=False,
                               live=lv, live_at="2026-12-06T09:30+09:00" if lv else None, weather=None,
                               boats=boats, picks=picks, result=None))
    T["venues"].append(v)
    return T


def test_backward_compat_old_today(env):
    daily.jsave(env.data / "today.json", old_today())
    T = daily.run(at("07:30"))
    assert T["status"] == "ok" and T["schema"] == 2
    r1, r2 = races_of(T)
    assert r1["pred_pre"] is None and r1["pred_live"]["picks"]
    assert r2["pred_pre"]["picks"] and r2["pred_live"] is None
    assert T["fetched_at"]


def test_backward_compat_old_pending(env):
    daily.jsave(env.data / "pending" / f"{DATE}.json",
                dict(date=DATE, races=[dict(jcd=4, rno=1, live=True, picks=dict(
                    win=["1"], place=["1"], exacta=["1-2"], quinella=["1-2"], trifecta=["1-2-3"]))]))
    env.k_text = "K"
    daily.run(at("07:00", "2026-12-07"))
    d = json.loads((env.data / "history" / "2026-12.json").read_text())["days"][DATE]
    assert d["races"] == 1 and d["pred_live"]["races"] == 1 and d["pred_pre"]["races"] == 0


def test_probabilities_sum_to_one_everywhere(env):
    daily.run(at("07:00"))
    env.before[(4, 1)] = before(scratched=(4,))
    env.before[(4, 2)] = before()
    T = daily.run(at("09:50"))
    for r in races_of(T):
        for p in (r["pred_pre"]["p"], (r["pred_live"] or {}).get("p")):
            if p:
                assert abs(sum(p) - 1) < 0.01
    assert daily.errors == []


def test_settle_ignores_live_picks_of_held_race(env):
    """照合待ちに直前の買い目が残っていても、保留レースなら直前予想の集計に入れない"""
    picks = dict(win=["1"], place=["1"], exacta=["1-2"], quinella=["1-2"], trifecta=["1-2-3"])
    daily.jsave(env.data / "pending" / f"{DATE}.json", dict(schema=2, date=DATE, races=[
        dict(jcd=4, rno=1, hold=True, pre=picks, live=picks)]))
    env.k_text = "K"
    daily.run(at("07:00", "2026-12-07"))
    d = json.loads((env.data / "history" / "2026-12.json").read_text())["days"][DATE]
    assert d["hold"] == 1 and d["pred_live"]["races"] == 0 and d["pred_pre"]["races"] == 1


def test_partial_failure_keeps_last_success_until_recovery(env):
    first = daily.run(at("09:25"))
    env.before[(4, 1)] = OSError("offline")
    failed = daily.run(at("09:35"))
    assert failed["update_failed"]
    assert failed["fetched_at"] == first["fetched_at"] != failed["attempted_at"]
    env.before[(4, 1)] = before()
    recovered = daily.run(at("09:50"))
    assert not recovered["update_failed"]
    assert recovered["fetched_at"] == recovered["attempted_at"]


def test_late_substitution_lookup_preserves_last_prediction(env, monkeypatch):
    env.before[(4, 1)] = before()
    daily.run(at("09:30"))
    previous = races_of(env.today())[0]
    env.before[(4, 1)] = before(subs={3: 5999})

    def slow_card(*args):
        daily._offset += daily.dt.timedelta(minutes=3)
        raise OSError("timeout")

    monkeypatch.setattr(daily.live, "racelist", slow_card)
    race = races_of(daily.run(at("09:58")))[0]
    assert not race["hold"]
    assert race["pred_live"] == previous["pred_live"]


def test_refresh_live_fetches_closest_deadline_first(env):
    """場コードが大きくても締切が近いレースを先に取る（前の場の取得待ちで締切をまたぐのを防ぐ）"""
    r1, e1 = program(jcd=4, deadlines=("10:05",))
    r2, e2 = program(jcd=24, deadlines=("09:42",))
    env.program = (r1 + r2, e1 + e2)
    daily.run(at("07:00"))
    env.before[(4, 1)] = before()
    env.before[(24, 1)] = before()
    env.calls.clear()

    def step_clock():
        daily._offset += daily.dt.timedelta(minutes=2)

    env.on_before = step_clock
    T = daily.run(at("09:39"))
    # 場24（09:42締切）を先に取るので 09:41 時点で間に合い、場4（10:05締切）も続けて取れる
    before_calls = [c for c in env.calls if c[0] == "before"]
    assert before_calls == [("before", 24, 1), ("before", 4, 1)]
    by_jcd = {v["jcd"]: v["races"][0] for v in T["venues"]}
    assert by_jcd[24]["live"] and by_jcd[4]["live"]


def test_prune_cache_keeps_recent_year_lzh_and_removes_old_live_html(env):
    live_old = daily.CACHE / "live" / "20261201" / "before_04_01.html"
    live_new = daily.CACHE / "live" / "20261205" / "before_04_01.html"
    lzh_mid = daily.CACHE / "raw" / "K" / "202611" / "k261115.lzh"    # 21日前: 再学習用に残す
    lzh_very_old = daily.CACHE / "raw" / "K" / "202509" / "k250901.lzh"  # 400日超: 消す
    for p in (live_old, live_new, lzh_mid, lzh_very_old):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    daily.prune_cache(daily.dt.date(2026, 12, 6))
    assert not live_old.parent.exists()
    assert live_new.exists()
    assert lzh_mid.exists()
    assert not lzh_very_old.exists()


def test_boats_include_avg_st_setsu_codes_and_ex_st(env):
    races, entries = program()
    for e in entries:
        e["setsu_codes"] = "132"
        e["setsu_pts"] = 8.0
        e["setsu_n"] = 3
    env.program = (races, entries)
    T = daily.run(at("07:00"))
    b0 = races_of(T)[0]["boats"][0]
    assert b0["setsu_codes"] == "132"
    assert "avg_st" in b0
    env.before[(4, 1)] = before()
    T = daily.run(at("09:40"))
    assert races_of(T)[0]["boats"][0]["ex_st"] == 0.15


def test_repeated_forbidden_pauses_this_run_and_recovers(env):
    from boatrace.http import Forbidden

    env.program = program(deadlines=("10:00", "10:05", "10:10", "10:15"))
    env.before[4, 1] = before()
    daily.run(at("09:40"))
    first = races_of(env.today())[0]
    assert first["live"]
    env.calls.clear()
    env.before = {(4, i): Forbidden("HTTP 403") for i in range(1, 5)}
    failed = daily.run(at("09:45"))
    assert failed["update_failed"]
    assert [c[2] for c in env.calls if c[0] == "before"] == [1, 2]
    assert all(r["live_update_failed"] for r in races_of(failed))
    assert races_of(failed)[0]["pred_live"] == first["pred_live"]
    env.before = {(4, i): before() for i in range(1, 5)}
    recovered = daily.run(at("09:50"))
    assert not recovered["update_failed"]
    assert all(r["live"] and not r.get("live_update_failed") for r in races_of(recovered))


def test_isolated_forbidden_does_not_block_other_races(env):
    from boatrace.http import Forbidden

    env.program = program(deadlines=("10:00", "10:05", "10:10", "10:15"))
    env.before = {(4, i): Forbidden("HTTP 403") if i % 2 else before() for i in range(1, 5)}
    races = races_of(daily.run(at("09:45")))
    assert [r["live"] for r in races] == [False, True, False, True]
