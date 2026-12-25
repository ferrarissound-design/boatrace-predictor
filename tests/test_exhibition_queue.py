"""同時刻帯の展示をまとめる。12/24の締切と所要時間に基づく模擬応答。"""
import datetime as dt
from types import SimpleNamespace

import pytest

from boatrace import daily, http, publication
from conftest import at, before, odds_table, program


def prepare(env, monkeypatch, deadlines, seconds, *, begin="11:33:33", odds_delay=28):
    races, entries = [], []
    for jcd, deadline in deadlines:
        a, b = program(jcd=jcd, deadlines=(deadline,))
        races.extend(a)
        entries.extend(b)
        env.before[jcd, 1] = before()
        env.odds[jcd, 1] = odds_table(updated=begin[:5])
    env.program = races, entries
    start = at(begin[:5]).replace(second=int(begin[-2:]))
    elapsed = 0.
    before_time = iter(seconds)

    def spend(duration):
        nonlocal elapsed
        budget = http.remaining()
        elapsed += min(duration, budget)
        if duration > budget:
            raise http.BudgetExpired("時間切れ")

    env.on_before = lambda: spend(next(before_time))
    env.on_odds = lambda: spend(odds_delay)
    monkeypatch.setattr(http, "time", SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(daily, "clock", lambda: start + dt.timedelta(seconds=elapsed))
    return start


@pytest.mark.parametrize("rush", ["true", "false"])
def test_exhibitions_first_with_time_reserved_for_initial_odds_and_publication(env, monkeypatch, rush):
    monkeypatch.setenv("BOATRACE_RUSH", rush)
    start = prepare(env, monkeypatch, [(2, "11:39"), (10, "11:36"), (8, "11:43")], [21, 10, 10])
    today = daily.run(start)
    assert not daily.errors
    assert [c[:2] for c in env.calls if c[0] in ("before", "odds")] == [
        ("before", 10), ("before", 2), ("before", 8), ("odds", 10)]
    assert daily.clock() == at("11:34").replace(second=42)
    assert daily.clock() <= at("11:36") - daily.LIVE_MARGIN
    publication.record(env.data, "ok", start, daily.clock() + dt.timedelta(seconds=12), True)
    shown = publication.published(env.data, daily.compact(today))
    assert len(shown) == 3 and all(version["live"] for _, _, version in shown.values())
    assert [key for key, (_, _, version) in shown.items() if version["odds_at"]] == [(10, 1)]
    assert shown[10, 1][2]["trial"]["accuracy_v1"]["orders"]["current"] == shown[10, 1][2]["live"]["trifecta"]


def test_slow_followup_stops_in_time_for_first_quote(env, monkeypatch):
    start = prepare(env, monkeypatch, [(10, "11:36"), (2, "11:39")], [21, 50])
    today = daily.run(start)
    races = {v["jcd"]: v["races"][0] for v in today["venues"]}
    assert not today["update_failed"]
    assert races[2]["live_check"]["code"] == "budget"
    assert races[10]["odds_at"] == at("11:34").replace(second=58).isoformat()
    assert not races[2]["live"] and ("odds", 2, 1) not in env.calls


def test_no_further_requests_after_successive_denials_even_with_pending_quotes(env, monkeypatch):
    start = prepare(env, monkeypatch, [(10, "11:36"), (2, "11:39"), (8, "11:43")], [21, 10, 10])
    env.before[2, 1] = env.before[8, 1] = http.Forbidden("403")
    today = daily.run(start)
    assert today["update_failed"] and not any(c[0] == "odds" for c in env.calls)
    assert next(v for v in today["venues"] if v["jcd"] == 10)["races"][0]["live"]


def test_revised_cutoff_invalidates_queued_exhibition(env, monkeypatch):
    start = prepare(env, monkeypatch, [(4, "11:36")], [35, 10])
    env.program = program(deadlines=("11:36", "11:39"))
    env.before[4, 2] = dict(before(), deadlines={1: "11:34", 2: "11:39"})
    first = daily.run(start)["venues"][0]["races"][0]
    assert first["deadline"] == "11:34" and not first["live"] and not first.get("odds_at")
    assert ("odds", 4, 1) not in env.calls

# 2026-12-24 c5bb1d46、未配信の最後の状態が「延期」だった28Rの更新21回。
# 実行開始、先頭の展示取得まで、展示からオッズ取得まで、同じ回の生成分と未配信分の締切。
TIMINGS = """
10:25:31 10 26 10:28 10:30 10:32
11:24:27 10 29 11:27 11:31 11:33
11:33:33 21 28 11:36 11:39
11:40:47 9 29 11:43 11:46 11:48
11:49:45 20 30 11:52 11:54
12:09:36 12 30 12:12 12:15 12:18
12:39:47 11 28 12:42 12:43 12:45
12:47:32 20 29 12:50 12:53 12:56
12:56:04 10 28 12:58 13:00
13:05:43 20 28 13:08 13:09
13:12:02 12 28 13:14 13:16 13:19
13:19:59 18 29 13:22 13:24
13:26:09 11 25 13:28 13:33
13:35:37 19 28 13:38 13:40
13:48:06 20 31 13:50 13:53 13:56
14:11:02 11 26 14:13 14:17
14:18:02 22 28 14:20 14:22 14:25
14:25:04 12 30 14:27 14:31
14:33:01 19 28 14:35 14:38
15:18:18 19 30 15:21 15:22 15:24
16:02:16 21 28 16:05 16:07 16:09 16:11
""".strip().splitlines()


@pytest.mark.parametrize("case", TIMINGS)
def test_queue_preserves_first_quote_and_finishes_early(env, monkeypatch, case):
    begin, initial, delay, *deadlines = case.split()
    monkeypatch.setenv("BOATRACE_RUSH", "true")
    # 後続は10秒、全場で展示済みと仮定。先頭の締切90秒前までに取れる展示を確認。
    start = prepare(env, monkeypatch, enumerate(deadlines, 1), [int(initial)] + [10]*3,
                    begin=begin, odds_delay=int(delay))
    today = daily.run(start)
    assert not daily.errors
    races = [v["races"][0] for v in today["venues"]]
    limit = at(deadlines[0]) - daily.ODDS_MARGIN
    available = (limit - start).total_seconds() - int(initial)
    assert sum(r["live"] for r in races) >= min(len(races), 1 + int(available // 10))
    assert races[0]["odds_at"] and daily.clock() <= at(deadlines[0]) - daily.LIVE_MARGIN
