"""公開後に取得版が変わるケースと、公開を優先した延期の回帰テスト。"""
import pytest

from boatrace import accuracy, audit, chain, daily, http, publication
from conftest import DATE, at, before, odds_table, program


def result(env):
    env.pay_results[4, 1] = dict(order="1-2-3", yen=1500, pop=4, note=None)
    today = daily.run(at("10:06"))
    saved = daily.jload(env.data / "today.json")
    assert today == saved
    assert audit.verify(env.data / "audit", daily.compact(today))
    return saved["venues"][0]["races"][0], daily.jload(env.data / "history/index.json")["delivery"]


def test_score_last_public_version_without_rewriting_audited_picks(env):
    daily.run(at("07:00"))
    env.before[4, 1] = before()
    env.odds[4, 1] = odds_table(1.4)
    first = daily.run(at("09:52"))["venues"][0]["races"][0]
    publication.record(env.data, "first", at("09:52"), at("09:55"), True)
    env.odds[4, 1] = odds_table(.01, "09:58")
    later = daily.run(at("09:58"))["venues"][0]["races"][0]
    publication.record(env.data, "late", at("09:58"), at("10:00"), True)
    race, stats = result(env)
    shown = race["result"]["published"]
    assert shown["state"] == "snapshot" and shown["at"] == at("09:55").isoformat()
    assert shown["value_picks"] == first["value_picks"] != later["value_picks"]
    assert race["value_picks"] == later["value_picks"]
    assert shown["scores"]["hits_value"] == daily.quick_hits(first["value_picks"], "1-2-3")
    assert stats["windows"]["n"] == 1 and not stats["issues"]
    for minute in ("5", "3", "1", "0"):
        assert stats["windows"][minute] == dict(live=1, odds=1)


@pytest.mark.parametrize("kind", ["missing", "held", "waiting"])
def test_missing_held_and_morning_only(env, kind):
    daily.run(at("07:00"))
    if kind == "held":
        env.before[4, 1] = before(subs={2: 5000})
    daily.run(at("09:54"))
    if kind != "missing":
        publication.record(env.data, "ok", at("09:54"), at("09:57"), True)
    race, stats = result(env)
    assert race["result"]["published"]["state"] == ("same" if kind == "waiting" else kind)
    assert stats["issues"][0]["code"] == ("held" if kind == "held" else "waiting")
    assert stats["windows"]["0"] == dict(live=0, odds=0)
    if kind != "missing":
        env.k_text = "K"
        assert daily.settle_day(daily.compact(daily.jload(env.data / "today.json")))
        day = daily.jload(env.data / "history/2026-12.json")["days"][DATE]
        assert day["delivery"]["issues"][0] == stats["issues"][0]


@pytest.mark.parametrize("stale", [False, True])
def test_keep_prior_quotes_but_compare_only_matching_six(env, stale):
    env.before[4, 1] = before()
    env.odds[4, 1] = odds_table(1.4)
    t = daily.run(at("09:49"))
    if stale:
        env.odds.clear()
        t = daily.run(at("09:52"))
    publication.record(env.data, "ok", at("09:52"), at("09:53"), True)
    env.k_text = "K"
    assert daily.settle_day(daily.compact(t))
    day = daily.jload(env.data/"history/2026-12.json")["days"][DATE]
    info = day["accuracy_v1"]
    assert info["orders_verified"] and info.get("orders_skipped", 0) == int(stale)
    assert bool(info.get("orders")) != stale
    assert day["published"]["value"]["races"] == 1
    assert day["delivery"]["windows"]["n"] == 3
    old = {"orders": {"current": [1, 0, 0, 0, 6, 0]}}
    summary = accuracy.summary([old, info])
    assert summary["legacy_orders"] == old["orders"]
    assert summary["orders"] == info.get("orders", {})


@pytest.mark.parametrize("exc,code,failed", [(http.BudgetExpired, "budget", False),
                                            (http.RetryLater, "fetch", True),
                                            (http.Forbidden, "blocked", True)])
def test_only_publication_budget_preserves_next_rush(env, exc, code, failed):
    env.program = program(deadlines=("10:22",))
    env.before[4, 1] = exc("test")
    t = daily.run(at("10:08"))
    assert t["venues"][0]["races"][0]["live_check"]["code"] == code
    assert bool(t.get("update_failed")) == failed
    assert (at("10:12") in chain.schedule_slots(at("10:08").date(), t)) != failed


def test_deliberate_deferral_does_not_ignore_backoff(monkeypatch):
    monkeypatch.setattr(http, "_retry_at", 0.)
    with http.time_budget(0):
        with pytest.raises(http.BudgetExpired):
            http.pause(1)
        assert not http._retry_at
        with pytest.raises(http.RetryLater):
            http.pause(10, backoff=True)
        assert http._retry_at > http.time.monotonic()
