import pandas as pd
import pytest

from boatrace import motor
from boatrace.compare_motor import compare
from boatrace.compare_gbm import course_history
from boatrace.features import form_ema
from test_compare_features import synth


def test_windows_and_reset():
    d = pd.DataFrame([dict(date=str(date.date()), jcd=1, motor_no=1, motor_2r=rate,
                           n=1, top2=1, residual=1., ex=.1, ex_n=1)
                      for date, rate in zip(pd.to_datetime(["2025-01-01", "2025-01-08", "2025-01-09",
                                                            "2025-01-31", "2025-02-01", "2025-02-02"]),
                                            [30, 31, 32, 33, 34, 0])])
    table, _ = motor.windows(d)
    assert table.motor_adj7.tolist() == pytest.approx([0, 1/6, 1/6, 0, 1/6, 0])
    assert table.motor_adj30.tolist() == pytest.approx([0, 1/6, 2/7, 3/8, 3/8, 0])


@pytest.mark.parametrize("kind", ["pre", "live"])
def test_compare(kind):
    r, e = synth(days=23)
    e["form"], _ = form_ema(e)
    e["motor_no"] = e.toban % 20 + 1
    table, _ = motor.windows(motor.daily_stats(e))
    r.loc[r.index[-1], "pay"] = "{}"
    result = compare(r, e, "2025-01-20", kind, course_history(e), table)
    assert result["first_races"] == result["races"] == 31
    assert len(result["weights"][0]) == (8 if kind == "live" else 7)


def test_venue_reset_applies_to_absent_numbers_but_not_other_venues():
    def day(j, m, d, rate):
        return dict(jcd=j, motor_no=m, date=f"2026-01-0{d}", motor_2r=rate,
                    n=2, top2=1, residual=.8, ex=.1, ex_n=2)

    history = pd.DataFrame([day(1, 7, 1, 30), day(2, 7, 1, 30)] +
                           [day(1, n, 2, 0) for n in range(10, 25)])
    result = motor.today_table(history, "2026-01-03", [day(1, 7, 3, 20), day(2, 7, 3, 20)])
    assert (1, 7) not in result
    assert motor.describe(result[2, 7]) == dict(week=[1, 2], month=[1, 2], trend=None)
    with pytest.raises(ValueError):
        motor.today_table(history, "2026-01-02", [day(1, 7, 2, 20)])


def test_stronger_racer_gets_less_credit_for_same_finish():
    _, e = synth(days=2)
    race = e.iloc[:6].copy()
    race["motor_no"] = race.waku
    target = race.index[0]
    race.loc[target, "nat_win"] = 3.
    weak = motor.daily_stats(race)
    race.loc[target, "nat_win"] = 8.
    strong = motor.daily_stats(race)
    assert weak.residual.iloc[0] > strong.residual.iloc[0]
    assert strong.residual.sum() == pytest.approx(0)


def test_cache_only_and_no_same_day_leak(env, monkeypatch):
    from boatrace import daily, download, parse
    from conftest import DATE, at, program, results

    monkeypatch.setattr(download, "lzh_path", lambda kind, day: env.data / f"{kind}{day}")
    for date in ("2026-12-05", DATE):
        for k in ("B", "K"):
            (env.data / f"{k}{date}").touch()
    calls = []
    def read(k, d):
        calls.append(str(d))
        return "cached"
    monkeypatch.setattr(download, "read_text", read)
    monkeypatch.setattr(parse, "parse_b", lambda _, date: program(date))
    def finish(_, date):
        races, rows = results(date)
        for row in rows:
            row.update(course=row["waku"], exhibition=6.8, motor_no=10+row["waku"], boat_no=1)
        return races, rows
    monkeypatch.setattr(parse, "parse_k", finish)
    today = daily.run(at("07:00"))
    assert not daily.errors and not daily.warnings
    boat = today["venues"][0]["races"][0]["boats"][0]
    assert boat["motor_form"]["week"] == [3, 3]
    daily.run(at("07:15"))
    assert calls == ["2026-12-05"] * 2


def test_deployed_motor_stages_and_missing_history():
    from boatrace.predict import Predictor
    from conftest import boat

    pred = Predictor()
    if pred.motor_model is None:
        pytest.skip("基準モデル更新後は補正を停止")
    boats = [dict(boat(i), exhibition=6.8, course=i) for i in [6, 5, 4, 2, 1]]
    for kind in ("pre", "live"):
        pred.motors = None
        base = pred.race(boats, 4, kind)
        pred.motors = {(3, 11): dict(motor_adj30=1.)}
        assert pred.race(boats, 4, kind)["p"] == base["p"]
        pred.motors = {(4, 11): dict(motor_adj30=1.)}
        updated = pred.race(boats, 4, kind)
        assert updated["motor_model"] == pred.motor_id
        assert updated["p"][0] > base["p"][0] and updated["p"][2] == 0
        assert updated["p"] == pred.race(boats[::-1], 4, kind)["p"]
        def conditional(res):
            markets, p = res["markets"]
            return markets[0][1, 0] / p[1]
        if kind == "live":
            assert conditional(updated) == pytest.approx(conditional(base))
        else:
            assert conditional(updated) > conditional(base)


def test_no_leakage_and_online_equivalence():
    _, e = synth(days=12)
    e["motor_no"] = e.waku
    today = e.date.max()
    earlier = motor.daily_stats(e[e.date < today])
    rows = e[e.date == today]
    table = motor.today_table(earlier, today, rows.to_dict("records"))
    changed = e.copy()
    changed.loc[rows.index, ["finish", "exhibition", "course"]] = [1, 7.5, 5]
    offline, _ = motor.windows(motor.daily_stats(changed))
    for row in offline[offline.date == today].to_dict("records"):
        online = table[row["jcd"], row["motor_no"]]
        for k in motor.FEATURES:
            assert online[k] == pytest.approx(row[k])


def test_zero_rate_period_resets_once_in_training_and_live():
    def rows(day, zeros, jcd=1, size=15):
        # 15台中9台で、場全体の判定境界の60%。
        return [dict(date=f"2026-01-0{day}", motor_no=m, motor_2r=0 if m <= zeros else 25,
                     jcd=jcd, n=1, top2=1, residual=.2, ex=.1, ex_n=1) for m in range(1, size+1)]

    history = rows(1, 0) + rows(2, 9) + rows(3, 15) + rows(4, 3, size=3)
    current = rows(5, 15)
    online = motor.today_table(pd.DataFrame(history), "2026-01-05", current)
    assert online[1, 1]["starts7"] == 3  # 初日分を切り、2〜4日を残す
    assert online[1, 7]["starts7"] == 2  # 4日目は不出走
    assert online[1, 14]["starts7"] == 1  # 3日目に個別に正から0へ
    later = rows(6, 8) + rows(7, 9) + rows(8, 15)
    other = rows(2, 15, jcd=2) + rows(3, 15, jcd=2)
    frame = pd.DataFrame(history + current + later + other).sample(frac=1, random_state=5)
    table, count = motor.windows(frame)
    assert count == 3  # 場1で2回、場2で1回
    by_key = table.set_index(motor.KEY)
    for number in (1, 7, 14):
        row = by_key.loc[(1, number, "2026-01-05")]
        for key in ["starts7", "starts30", *motor.FEATURES]:
            assert row[key] == pytest.approx(online[1, number][key])
    assert by_key.at[(1, 1, "2026-01-07"), "starts7"] == 0
    assert by_key.at[(1, 1, "2026-01-08"), "starts7"] == 1
    assert by_key.at[(2, 1, "2026-01-03"), "starts7"] == 1
