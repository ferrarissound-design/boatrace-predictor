"""速報は単一の有効な3連単だけ、翌日精算は公式の着順と矛盾しない払戻だけを使う。"""
import pytest

from boatrace import daily, live, settlement
from conftest import DATE, at, results


def cells(*parts, rno=1):
    href = f"/owpc/pc/race/raceresult?rno={rno}&amp;jcd=04&amp;hd=20261206"
    return "".join(f'<td class="is-payout" data-href="{href}">{part}</td>' for part in parts)


def order(lanes):
    return "-".join(f'<span class="numberSet1_number is-boatColor{n}">{n}</span>' for n in lanes)


def test_payout_cells_do_not_include_popularity_in_yen():
    html = cells(order("123"), "&yen;1,240", "4")
    html += cells(order("642"), "<span>￥１２５０</span>", "返還艇 3", rno=2)
    rows = live.parse_pay(html)["results"]
    assert rows[4, 1] == dict(order="1-2-3", yen=1240, pop=4, note=None)
    assert rows[4, 2] == dict(order="6-4-2", yen=1250, pop=None, note="返還艇 3")


@pytest.mark.parametrize("lanes, amount", [
    ("113", "&yen;700"), ("129", "&yen;700"), ("13", "&yen;700"),
    ("123", ""), ("123", "&yen;1,24"), ("123", "&yen;0"),
])
def test_bad_cell_does_not_score_or_block_other_results(lanes, amount):
    rows = live.parse_pay(cells(order(lanes), amount, "4") +
                          cells(order("642"), "&yen;820", "1", rno=2))["results"]
    assert rows[4, 1]["pending"] == "invalid"
    assert rows[4, 1]["order"] is rows[4, 1]["yen"] is None
    assert rows[4, 2]["order"] == "6-4-2"


def test_never_build_an_order_from_separate_cells():
    html = cells(order("12"), "&yen;800", order("3"))
    assert live.parse_pay(html)["results"][4, 1]["order"] is None


def test_two_finishers_with_no_valid_trifecta():
    # 12/18 芦屋10R の払戻一覧では組番欄に着順が残る。
    html = cells(order("61"), "<span>不成立</span>", "<span>返</span>")
    assert live.parse_pay(html)["results"][4, 1]["pending"] == "refund"


def test_ambiguous_results_are_not_counted_as_misses_or_cancellations(env):
    html = cells(order("123"), "&yen;1,240", "4") + cells(order("132"), "&yen;840", "1")
    html += cells("不 成 立", rno=2) + cells("特払い", "&yen;70", rno=3)
    env.pay_results = live.parse_pay(html)["results"]
    rows = daily.run(at("11:10"))["venues"][0]["races"]
    assert [r["result_pending"] for r in rows] == ["multiple", "refund", "special"]
    assert all(r["result"] is None and not r.get("cancelled") for r in rows)

    # 曖昧な速報だけを再照会し、組番確定・中止が判明すれば理由を消す。
    html = cells(order("132"), "&yen;840", "1") + cells("レース 中止", rno=2) + cells("全額返還", rno=3)
    env.pay_results = live.parse_pay(html)["results"]
    first, second, third = daily.run(at("11:30"))["venues"][0]["races"]
    assert first["result"]["order"] == "1-3-2" and "result_pending" not in first
    assert second["cancelled"] and "result_pending" not in second
    assert third["result_pending"] == "refund" and third["result"] is None


def issues(races, boats):
    return settlement.problems(dict(races=races), races, boats, set())


@pytest.mark.parametrize("bt, combo", [
    ("win", "6"), ("place", "3"), ("exacta", "2-1"),
    ("quinella", "1-3"), ("trifecta", "1-3-2"),
])
def test_payout_must_match_finish(bt, combo):
    races, boats = results(n=1)
    races[0]["pay"][bt][0]["combo"] = combo
    assert settlement.TICKETS[bt][0] in issues(races, boats)[0]["reason"]


@pytest.mark.parametrize("fault", ["toban", "duplicate", "reverse", "winner"])
def test_suspect_official_results_wait_before_learning_and_recover(env, fault):
    batch = daily.compact(daily.run(at("07:00")))
    env.k_text = "K"
    races, boats = env.results
    pay = races[0]["pay"]
    if fault == "toban":
        boats[5]["toban"] = boats[0]["toban"]
    elif fault == "duplicate":
        pay["exacta"].append(pay["exacta"][0])
    elif fault == "reverse":
        pay["quinella"].append(dict(combo="2-1", yen=900))
    else:
        pay["win"][0]["combo"] = "6"
    before = (env.data / "racer_form.json").read_bytes()
    status = {}
    assert not daily.settle_day(batch, status)
    assert status["races"][0]["rno"] == 1
    assert (env.data / "racer_form.json").read_bytes() == before
    assert not (env.data / "history/2026-12.json").exists()
    env.results = results()
    assert daily.settle_day(batch)
    assert daily.jload(env.data / "history/2026-12.json")["days"][DATE]["races"] == 3


@pytest.mark.parametrize("rank", [1, 2, 3])
def test_tied_boats_can_have_multiple_winning_orders(rank):
    races, boats = results(n=1)
    boats[rank].update(finish=rank, finish_code=f"{rank:02d}")
    pay = races[0]["pay"]
    if rank == 1:
        pay["win"].append(dict(combo="2", yen=120))
        pay["exacta"].append(dict(combo="2-1", yen=850))
    elif rank == 2:
        pay["place"].append(dict(combo="3", yen=110))
        pay["exacta"].append(dict(combo="1-3", yen=800))
        pay["quinella"].append(dict(combo="3-1", yen=200))
    combo = {1: "2-1-3", 2: "1-3-2", 3: "1-2-4"}[rank]
    pay["trifecta"].append(dict(combo=combo, yen=2300))
    assert not issues(races, boats)
    picks = {bt: [] for bt in daily.BETS}
    picks["trifecta"] = ["1-2-3", combo]
    assert daily._add(daily._blank(), picks, pay, set())["trifecta"] == [2, 3800, 1]


def test_one_place_refund_and_special_payments_are_allowed():
    races, boats = results(n=1, order=(5, 6, 2), refund_waku=1)
    pay = races[0]["pay"]
    pay["place"] = [dict(combo="6", yen=200)]  # 12/21 浜名湖5Rは2着艇だけ
    pay["quinella"][0]["combo"] = "6-5"
    pay.update(trifecta=[], trifecta_note="特払 70")
    assert not issues(races, boats)
    pay.update(place=[], place_note="不成立", quinella=[], quinella_note="全額返還")
    assert not issues(races, boats)


def test_fully_refunded_race_does_not_require_a_winner():
    races, boats = results(n=1)
    races[0]["pay"] = {k + "_note": "不成立" for k in settlement.TICKETS}
    for boat in boats:
        boat.update(finish=None, finish_code="F")
    assert not issues(races, boats)


def test_tied_third_does_not_record_an_arbitrary_podium(env):
    batch = daily.compact(daily.run(at("07:00")))
    env.k_text = "K"
    races, boats = env.results
    boats[3].update(finish=3, finish_code="03")
    races[0]["pay"] = dict(races[0]["pay"], trifecta=[dict(combo="1-2-3", yen=1500),
                                                      dict(combo="1-2-4", yen=1900)])
    assert daily.settle_day(batch)
    day = daily.jload(env.data / "history/2026-12.json")["days"][DATE]
    assert [r["o"] for r in day["list"]] == [None, "1-2-3", "1-2-3"]
    assert day["races"] == 3
