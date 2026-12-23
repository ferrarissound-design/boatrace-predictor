"""競走成績の欠落・中止・遅配による精算と選手の学習順の回帰テスト。"""
from datetime import date

import pytest

from boatrace import daily, download, settlement
from boatrace.features import POINTS
from boatrace.model import settle, winning_payout
from boatrace.parse import cancelled_k, parse_k
from conftest import DATE, at, results

NEXT = "2026-12-07"
AFTER = "2026-12-08"


def pending(env):
    return daily.jload(env.data / "history/index.json")["pending"]


def test_non_contest_only_refunds_affected_bet_types():
    # 12/18 芦屋10R。単勝と2連単のみ成立。複勝・2連複・3連単は不成立。
    text = """21KBGN
    10R 予選 H1800m 晴 風 東 1m 波 1cm
    単勝 6 340
    複勝 不成立
    ２連単 6-1 300 人気 2
    ２連複 不成立
    ３連単 不成立
21KEND"""
    races, _ = parse_k(text, "2026-12-18")
    pay = races[0]["pay"]
    assert not settlement.missing_payments(pay)
    picks = dict(win=["1"], place=["1"], exacta=["6-1"], quinella=["1-6"], trifecta=["1-6-2"])
    row = daily._add(daily._blank(), picks, pay, set())
    assert row["win"] == [1, 0, 0] and row["exacta"] == [1, 300, 1]
    assert row["place"] == row["quinella"] == row["trifecta"] == [1, 100, 0]
    assert settle("win", "6", pay, set()) == 340
    assert settle("win", "1", {"win_note": "全額返還"}, set()) == 100
    assert winning_payout("win", "1", {"win_note": "全額返還"}) == 0
    assert settle("win", "1", {"win_note": "返還艇 2"}, {2}) == 0


def test_one_place_payout_can_be_complete():
    pay = results()[0][0]["pay"]
    pay["place"] = [dict(combo="4", yen=890)]
    assert not settlement.missing_payments(pay)


@pytest.mark.parametrize("fault", ["payout", "venue", "entry", "duplicate", "race"])
def test_incomplete_data_does_not_finalize_or_advance_learning(env, fault):
    daily.run(at("07:00"))
    env.k_text = "K"
    races, entries = env.results
    if fault == "payout":
        races[0]["pay"] = dict(races[0]["pay"], trifecta=[])
    elif fault == "venue":
        env.results = results(jcd=5)
    elif fault == "entry":
        entries.pop()
    elif fault == "duplicate":
        races.append(races[0])
    else:
        races.pop()
        del entries[-6:]
    before = (env.data / "racer_form.json").read_bytes()
    t = daily.run(at("07:00", NEXT))
    assert t["date"] == NEXT and t["venues"]
    assert pending(env)[0]["races"][0]["jcd"] == 4
    assert not (env.data / "history/2026-12.json").exists()
    assert (env.data / "pending" / f"{DATE}.json").exists()
    assert (env.data / "racer_form.json").read_bytes() == before
    env.results = results()
    daily.run(at("07:20", NEXT))
    assert not pending(env)
    assert daily.jload(env.data / "history/2026-12.json")["days"][DATE]["races"] == 3


def test_explicit_cancellations_skip_only_identified_races(env):
    assert cancelled_k("22KBGN\n  12R 中 止\n22KEND", DATE) == {(22, 12)}
    daily.run(at("07:00"))
    env.k_text = "04KBGN\n  3R 中 止\n04KEND"
    env.results = results(n=2)
    daily.run(at("07:00", NEXT))
    assert not pending(env)
    assert daily.jload(env.data / "history/2026-12.json")["days"][DATE]["races"] == 2


def test_whole_program_cancelled_does_not_require_a_k_file(env):
    batch = daily.compact(daily.run(at("07:00")))
    for r in batch["races"]:
        r["cancelled"] = True
    assert daily.settle_day(batch)
    assert not (env.data / "history/2026-12.json").exists()


def test_delayed_earliest_result_blocks_newer_ema_until_it_arrives(env, monkeypatch):
    daily.jsave(env.data / "racer_form.json", dict(as_of="2026-12-05", ema={"4001": 5.0}))
    daily.jsave(env.data / "racer_st.json", dict(as_of="2026-12-05", ema={"4001": .2}))
    delivered = {NEXT}
    original = daily.read_text

    def read(kind, d):
        if kind == "K":
            return d.isoformat() if d.isoformat() in delivered else None
        return original(kind, d)

    def parse(text, day):
        assert text == day
        rows, boats = results(date=day, order=(1, 2, 3) if day == DATE else (2, 3, 1))
        for e in boats:
            e["st"] = .15 if day == DATE else .25
        return rows, boats

    monkeypatch.setattr(daily, "read_text", read)
    monkeypatch.setattr(daily, "parse_k", parse)
    daily.run(at("07:00"))
    daily.run(at("07:00", NEXT))
    daily.run(at("07:00", AFTER))
    assert [i["date"] for i in pending(env)] == [DATE, NEXT]
    assert DATE in pending(env)[1]["reason"]
    assert all(item["applied_through"] == "2026-12-05" for item in pending(env))
    assert all("retry_at" not in item for item in pending(env))
    assert daily.jload(env.data / "racer_form.json")["as_of"] == "2026-12-05"
    assert daily.jload(env.data / "racer_st.json")["as_of"] == "2026-12-05"
    delivered.add(DATE)
    daily.run(at("07:15", AFTER))
    assert pending(env) == []
    assert list(daily.jload(env.data / "history/2026-12.json")["days"]) == [DATE, NEXT]
    assert daily.jload(env.data / "racer_st.json")["as_of"] == NEXT
    form = daily.jload(env.data / "racer_form.json")
    expected = 5.
    for rank in [1]*3 + [3]*3:
        expected = .8*expected + .2*POINTS[rank]
    assert form["as_of"] == NEXT
    assert form["ema"]["4001"] == pytest.approx(expected, abs=.001)


def test_bad_cache_is_not_reused_and_retry_is_throttled(env):
    daily.run(at("07:00"))
    cache = daily.lzh_path("K", date.fromisoformat(DATE))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(b"invalid fixture")
    env.k_text = "K"
    env.results = results(n=2)
    daily.run(at("07:00", NEXT))
    first = pending(env)
    assert not cache.exists() and first[0]["races"][0]["rno"] == 3
    assert first[0]["retry_at"] == at("13:00", NEXT).isoformat()
    env.results = results()
    env.calls.clear()
    daily.run(at("07:30", NEXT))
    assert ("read", "K", DATE) not in env.calls
    assert pending(env) == first
    daily.run(at("13:05", NEXT))
    assert ("read", "K", DATE) in env.calls
    assert pending(env) == []
    assert not list(cache.parent.glob("*.invalid"))


def test_wrong_archive_day_is_not_applied(env):
    daily.run(at("07:00"))
    env.k_text = "04KBGN\n第 4日   2026/12/ 5   ボートレース平和島\n04KEND"
    daily.run(at("07:00", NEXT))
    assert pending(env)[0]["date"] == DATE
    assert not (env.data / "history/2026-12.json").exists()


def test_unavailable_archive_does_not_stop_today_or_quarantine(env):
    daily.run(at("07:00"))
    env.k_text = RuntimeError("HTTP 503")
    t = daily.run(at("07:00", NEXT))
    assert pending(env)[0]["date"] == DATE
    assert t["date"] == NEXT and t["venues"]
    assert "retry_at" not in pending(env)[0]
    env.k_text = "K"
    daily.run(at("07:15", NEXT))
    assert pending(env) == []


def test_old_missing_marker_is_retried_only_for_unsettled_date(env, monkeypatch, tmp_path):
    today = "2026-12-10"
    daily.run(at("07:00"))
    daily.jsave(env.data / "racer_form.json", dict(as_of="2026-12-04", ema={}))
    daily.jsave(env.data / "racer_st.json", dict(as_of="2026-12-05", ema={}))
    monkeypatch.setattr(download, "MISSING", tmp_path / "missing.json")
    other = {"K20261201": True, "B20261206": True}
    daily.jsave(download.MISSING, dict(other, K20261206=True))
    fallback = daily.read_text
    calls = []

    def read(kind, d):
        if kind != "K":
            return fallback(kind, d)
        # 初回は依然として未公開、次の取得で公開されたとする。
        assert daily.jload(download.MISSING) == other
        calls.append(d)
        if len(calls) == 1:
            daily.jsave(download.MISSING, dict(other, K20261206=True))
            return None
        return "K"

    monkeypatch.setattr(daily, "read_text", read)
    daily.run(at("07:00", today))
    item = pending(env)[0]
    assert item["reason"] == "競走成績の公開待ち"
    assert item["applied_through"] == "2026-12-04"
    assert item["retry_at"] == at("13:00", today).isoformat()
    daily.run(at("12:55", today))
    assert pending(env)[0] == item and len(calls) == 1
    daily.run(at("13:01", today))
    assert len(calls) == 2 and not pending(env)
    assert daily.jload(download.MISSING) == other
    for name in ("racer_st.json", "racer_form.json"):
        assert daily.jload(env.data / name)["as_of"] == DATE
