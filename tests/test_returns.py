import json

from boatrace import daily, returns
from conftest import DATE, at, before, odds_table


def test_only_previous_30_days_and_winning_tickets(tmp_path):
    def day(n, paid, hit=1):
        return {"list": [{"vp": {"win": [["1", .2, 6., 1.2, paid, hit]]}}] * n}

    (tmp_path / "2026-11.json").write_text(json.dumps({"days": {
        "2026-11-01": day(10, 300), "2026-11-02": day(9, 480),
        "2026-11-30": day(1, 100, 0)}}))
    path = tmp_path / "2026-12.json"
    path.write_text(json.dumps({"days": {"2026-12-02": day(20, 600)}}))
    assert returns.factors(tmp_path, "2026-12-02") == {}
    path.write_text(json.dumps({"days": {"2026-12-01": day(1, 480), "2026-12-02": day(20, 600)}}))
    assert returns.factors(tmp_path, "2026-12-02") == {("win", 0): .8}


def test_return_filter_and_reranking():
    items = [dict(combo=str(i), odds=10, ev=ev) for i, ev in enumerate([3, 2, 1.5, 1.4, 1.1])]
    selected = returns.return_picks({"win": items, "place": items},
                                    {("win", 0): .9, ("win", 1): .7, ("win", 2): .55})
    assert [x["combo"] for x in selected["win"]] == ["3", "1"]
    assert selected["win"][1]["adjusted_odds"] == 5.5
    assert selected["place"] == [] and items[1]["ev"] == 2


def test_return_mode_settlement_and_missing_odds(env, monkeypatch):
    daily.run(at("07:00"))
    for rno in (1, 2, 3):
        env.before[(4, rno)] = before()
    env.odds[(4, 1)] = odds_table()
    env.odds[(4, 2)] = odds_table(rate=.1)
    monkeypatch.setattr(returns, "factors", lambda *_: {("win", i): 1 for i in range(4)})
    today = daily.run(at("09:55"))
    r1, r2, r3 = today["venues"][0]["races"][:3]
    assert r1["return_picks"]["win"][0]["combo"] == "1"
    assert not any(r2["return_picks"].values())
    assert r3["return_picks"] is None
    env.b_text = None
    env.k_text = "K"
    daily.run(at("07:00", "2026-12-07"))
    day = json.loads((env.data / "history/2026-12.json").read_text())["days"][DATE]
    assert day["pred_return"]["races"] == day["return_baseline"]["races"] == 2
    assert day["pred_return"]["skip"] == 1
    assert day["pred_return"]["bets"]["win"]["ret"] == 150
