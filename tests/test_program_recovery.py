"""当日の予想と、番組表の不足・過去日の照合エラーの分離。"""
import datetime as dt

import pytest

from boatrace import audit, chain, daily, download, publication
from conftest import DATE, at, before, program


def races(today):
    return today["venues"][0]["races"]


def pending(env):
    return daily.jload(env.data / "history/index.json")["pending"]


@pytest.mark.parametrize("bad", ["missing", "duplicate", "toban", "race"])
def test_partial_program_holds_only_broken_race_and_recovers(env, bad):
    cards, boats = env.program
    if bad == "missing":
        boats.pop(5)
    elif bad == "duplicate":
        boats[5]["waku"] = 1
    elif bad == "toban":
        boats[5]["toban"] = 4001
    else:
        cards.append(cards[0])
    path = download.lzh_path("B", dt.date.fromisoformat(DATE))
    path.parent.mkdir(parents=True)
    path.write_bytes(b"broken")
    env.before[4, 1] = before()
    first = daily.run(at("09:25"))
    held, other, _ = races(first)
    assert not path.exists() and path.with_suffix(".lzh.invalid").exists()
    assert held["program_missing"] and "番組表" in held["hold"]["reason"]
    assert not held["boats"] and not any(held["picks"].values())
    assert held["pred_pre"] is held["pred_live"] is None
    assert other["pred_pre"] and not first["update_failed"]
    assert ("before", 4, 1) not in env.calls
    assert env.calls.count(("read", "B", DATE)) == 1
    publication.record(env.data, "first", at("09:25"), at("09:26"), True)
    assert publication.published(env.data, daily.compact(first))[4, 1][2]["program_missing"]

    # 再取得した番組で他のレースの選手が変わっていても、既存の予想は維持する。
    env.program = program()
    env.program[1][6]["toban"] = 5999
    fixed = daily.run(at("09:40"))
    race, sibling, _ = races(fixed)
    assert not path.with_suffix(".lzh.invalid").exists()
    assert not race.get("program_missing") and not race["hold"]
    assert len(race["boats"]) == 6 and race["pred_pre"]["p"][5] > 0
    assert race["live"] and race["pred_live"] and fixed["audit_head"] != first["audit_head"]
    assert sibling == other
    assert (4, 1) in audit.verify(env.data / "audit", daily.compact(fixed))
    daily.run(at("09:50"))
    assert not daily.errors and env.calls.count(("read", "B", DATE)) == 2


def test_failed_program_retry_does_not_block_live_or_score_after_close(env):
    env.program[1].pop(5)
    daily.run(at("07:00"))
    publication.record(env.data, "first", at("07:00"), at("07:01"), True)
    env.b_text = RuntimeError("HTTP 503")
    env.before[4, 2] = before()
    current = daily.run(at("09:55"))
    assert races(current)[0]["hold"] and races(current)[1]["live"]
    assert any("503" in msg for msg in daily.warnings)

    env.b_text = "B"
    env.program = program()
    env.calls.clear()
    env.pay_results[4, 1] = dict(order="1-2-3", yen=1500, pop=4, note=None)
    closed = daily.run(at("10:10"))
    held = races(closed)[0]
    assert ("read", "B", DATE) not in env.calls
    assert held["hold"] and held["result"]["hits"] is None
    assert held["result"]["published"]["state"] == "held"
    assert held["result"]["published"]["program_missing"]
    assert (4, 1) in audit.verify(env.data / "audit", daily.compact(closed))

    env.k_text = "K"
    daily.run(at("07:00", "2026-12-07"))
    assert not pending(env) and not daily.errors
    day = daily.jload(env.data / "history/2026-12.json")["days"][DATE]
    assert day["races"] == day["pred_pre"]["races"] == 2
    assert day["published"]["hit"]["races"] == 2
    assert [r["r"] for r in day["list"]] == [2, 3]
    assert day["delivery"]["coverage"]["held"] == 1


def test_no_forecast_if_program_retrieval_crosses_close(env, monkeypatch):
    env.program[1].pop(5)
    daily.run(at("07:00"))
    env.program = program()

    def slow_read(kind, date):
        daily._offset += dt.timedelta(minutes=2)
        return env.read_text(kind, date)

    monkeypatch.setattr(daily, "read_text", slow_read)
    late = daily.run(at("09:59"))
    assert races(late)[0]["pred_pre"] is None and races(late)[0]["hold"]
    assert ("before", 4, 1) not in env.calls
    assert (4, 1) in audit.verify(env.data / "audit", daily.compact(late))


def test_old_result_errors_do_not_cancel_today_rush_or_mask_today_failure(env):
    date = "2026-12-03"
    daily.jsave(env.data / f"pending/{date}.json", dict(date=date, races=[dict(jcd=4, rno=1)]))
    env.program = program(deadlines=("10:22",))
    env.before[4, 1] = before()
    current = daily.run(at("10:08"))
    assert races(current)[0]["live"] and not current["update_failed"]
    assert current["updated_at"] == current["attempted_at"]
    assert chain.plan(at("10:08"), current) == (240, False)
    assert daily.errors and date in (daily.WORK / "errors.txt").read_text()
    assert pending(env)[0]["date"] == date
    env.before[4, 1] = RuntimeError("HTTP 503")
    failed = daily.run(at("10:12"))
    assert failed["update_failed"] and failed["updated_at"] == current["updated_at"]
    assert date in (daily.WORK / "errors.txt").read_text()
    assert "503" in (daily.WORK / "errors.txt").read_text()


def test_broken_pending_is_kept_and_blocks_only_newer_results(env):
    folder = env.data / "pending"
    folder.mkdir()
    bad = folder / "2026-12-04.json"
    bad.write_text("{")
    daily.jsave(folder / "2026-12-05.json", dict(date="2026-12-05", races=[]))
    env.before[4, 1] = before()
    current = daily.run(at("09:40"))
    assert races(current)[0]["live"] and not current["update_failed"]
    assert bad.read_text() == "{" and daily.errors
    first, second = pending(env)
    assert first["date"] == "2026-12-04" and "照合処理に失敗" in first["reason"]
    assert first["date"] in second["reason"]
    assert not any(c[:2] == ("read", "K") for c in env.calls)


def test_all_races_pending_and_omitted_race_in_second_archive_are_retried(env):
    env.program = program(deadlines=("10:00",))
    env.program[1].pop()
    first = daily.run(at("07:00"))
    assert first["update_failed"] and races(first)[0]["program_missing"]
    assert daily.errors and not first.get("updated_at")
    path = download.lzh_path("B", dt.date.fromisoformat(DATE))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"another incomplete archive")
    env.program = program(jcd=5, deadlines=("10:00",))
    second = daily.run(at("08:00"))
    assert races(second)[0]["program_missing"] and not path.exists()
    env.program = program(deadlines=("10:00",))
    third = daily.run(at("09:00"))
    assert races(third)[0]["pred_pre"] and not third["update_failed"]
    assert third["updated_at"] == third["attempted_at"]


def test_existing_short_roster_is_removed_before_live_fetch(env):
    old = daily.run(at("07:00"))
    races(old)[0]["boats"].pop()
    daily.jsave(env.data / "today.json", old)
    env.b_text = None
    env.before[4, 1] = before()
    held = daily.run(at("09:35"))
    assert races(held)[0]["program_missing"]
    assert ("before", 4, 1) not in env.calls
    assert (4, 1) in audit.verify(env.data / "audit", daily.compact(held))
    env.b_text = "B"
    fixed = daily.run(at("09:45"))
    assert races(fixed)[0]["live"] and len(races(fixed)[0]["boats"]) == 6
    assert (4, 1) in audit.verify(env.data / "audit", daily.compact(fixed))
