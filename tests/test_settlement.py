"""出走変更と成績集計の回帰テスト。"""
from conftest import DATE, at, before, odds_table
from boatrace import daily
from boatrace.model import settle


def test_late_predictions_excluded(env):
    # 3レースとも11時までに締切
    pending = daily.compact(daily.run(at("12:00")))
    env.k_text = "K"
    daily.settle_day(pending)
    history = daily.jload(env.data / "history" / f"{DATE[:7]}.json", {})
    day = history.get("days", {}).get(DATE)
    assert not day or day["pred_pre"]["races"] == 0


def test_empty_result_keeps_pending(env):
    pending = daily.compact(daily.run(at("07:00")))
    env.k_text = "K"
    env.results = ([], [])
    assert not daily.settle_day(pending)


def test_scratched_boat_removed_after_odds_failure(env):
    env.before[4, 1] = before()
    env.odds[4, 1] = odds_table(rate=10)
    race = daily.run(at("09:40"))["venues"][0]["races"][0]
    combo = race["value_picks"]["win"][0]["combo"]
    env.before[4, 1] = before(scratched=(int(combo),))
    env.odds.clear()
    race = daily.run(at("09:50"))["venues"][0]["races"][0]
    assert race["boats"][int(combo) - 1]["scratched"]
    assert all(x["combo"] != combo for x in (race["value_picks"] or {}).get("win", []))


def test_special_payment():
    pay = {"win": [], "win_note": "特払 70"}
    assert settle("win", "1", pay, set()) == 70
    assert settle("win", "1", pay, {1}) == 100
    picks = {bt: [] for bt in daily.BETS}
    picks["win"] = ["1"]
    assert daily._add(daily._blank(), picks, pay, set())["win"] == [1, 70, 0]


def test_deadline_inclusive_and_preserves_earlier_prediction(env, monkeypatch):
    # 照合待ちを手で組み替えるため、監査記録のない旧データで確認する。
    monkeypatch.setattr(daily.audit, "append", lambda *_: (None, []))
    pending = daily.compact(daily.run(at("07:00")))
    race = pending["races"][0]
    race.update(live=race["pre"], live_at=at("10:00").isoformat())
    pending["races"][1]["pre_at"] = at("10:30").isoformat()
    env.k_text = "K"
    assert daily.settle_day(pending)
    day = daily.jload(env.data / "history" / f"{DATE[:7]}.json")["days"][DATE]
    assert day["races"] == day["pred_pre"]["races"] == 2
    assert day["pred_live"]["races"] == 0
