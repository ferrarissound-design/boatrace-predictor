import pytest

from boatrace import audit, chain, daily, live, publication
from conftest import DATE, at, before, odds_table, program


def schedule_page():
    links = "".join(f'<th><a href="/owpc/pc/race/beforeinfo?rno={i}&amp;jcd=21&amp;hd=20261206">{i}R</a></th>'
                    for i in range(1,13))
    times = "09:22 09:48 10:13 10:38 11:04 11:30 11:56 12:22 12:50 13:19 13:54 14:28".split()
    cells = "".join(f'<td class=" ">{time}</td>' for time in times)
    return (f'<table><thead><tr>{links}</tr></thead><tbody><tr><td colspan="2">締切予定時刻</td>'
            f'{cells}</tr></tbody></table>締切予定時刻が変更されております。')


def test_deadline_table_requires_valid_identity_and_columns(monkeypatch):
    page = schedule_page()
    parse = lambda s: live.parse_deadlines(s, DATE, 21)
    assert parse(page)[1] == "09:22" and parse(page)[12] == "14:28"
    assert not parse(page.replace("09:48","10:99"))
    assert not parse(page.replace("09:48","09:21"))
    assert not parse(page.replace('<td class=" ">09:48</td>', ''))
    assert not parse(page.replace("rno=4","rno=5"))
    assert not parse(page.replace("20261206","20261207"))
    assert not live.parse_deadlines(page, DATE, 23)
    monkeypatch.setattr(live.http,"get",lambda url:page.encode())
    with pytest.raises(live.ParseError, match="変更後"):
        live.beforeinfo(DATE,23,1)


def test_exhibition_pending_still_updates_all_times_and_resumes(env):
    env.program = program(jcd=21, deadlines=("08:47","09:13","09:39"))
    times = live.parse_deadlines(schedule_page(), DATE, 21)
    env.before[21,1] = dict(before(ready=False), deadlines=times)
    early = daily.run(at("08:30"))
    races = early["venues"][0]["races"]
    assert [r["deadline"] for r in races] == ["09:22","09:48","10:13"]
    assert races[0]["program_deadline"] == "08:47"
    assert not races[0]["live"]
    assert ("before",21,2) not in env.calls
    assert at("09:22") in chain.missing_quotes(at("08:30").date(), early)
    env.before[21,1] = dict(before(), deadlines=times)
    env.odds[21,1] = odds_table(updated="09:10")
    late = daily.run(at("09:11"))
    race = late["venues"][0]["races"][0]
    assert race["live"] and race["odds_at"]
    assert race["pred_pre"] == races[0]["pred_pre"]
    assert len(audit.verify(env.data/"audit", daily.compact(late))) == 3
    publication.record(env.data, "ready", at("09:11"), at("09:12"), True)
    assert publication.published(env.data, daily.compact(late))[21,1][2]["live"]


def test_later_table_recovers_prior_open_race_once(env):
    env.program = program(deadlines=("09:05","09:30","10:00"))
    times = {1:"09:40",2:"10:05",3:"10:35"}
    env.before[4,2] = dict(before(ready=False), deadlines=times)
    env.before[4,1] = dict(before(), deadlines=times)
    t = daily.run(at("09:20"))
    assert t["venues"][0]["races"][0]["live"]
    assert [c for c in env.calls if c[0]=="before"] == [("before",4,2),("before",4,1)]


def test_moved_earlier_disallows_late_fetch_and_publication(env):
    env.before[4,1] = before()
    daily.run(at("09:34"))
    publication.record(env.data,"first",at("09:34"),at("09:35"),True)
    daily.run(at("09:45"))
    publication.record(env.data,"late",at("09:45"),at("09:46"),True)
    env.before[4,1] = dict(before(), deadlines={1:"09:40"})
    env.calls.clear()
    t = daily.run(at("09:50"))
    assert not t["venues"][0]["races"][0]["pred_live"]
    assert not any(c[0]=="odds" and c[2]==1 for c in env.calls)
    assert t["venues"][0]["races"][0]["deadline"]=="09:40"
    assert publication.published(env.data,daily.compact(t))[4,1][1]=="first"
    assert not daily.run(at("10:00"))["update_failed"]


def test_final_results_and_past_times_are_not_rewritten():
    venue = {"races":[dict(rno=1,deadline="08:30",result={"order":"1-2-3"}),
                      dict(rno=2,deadline="08:55")]}
    assert not daily.update_deadlines(DATE,venue,{1:"09:30",2:"09:00"},at("09:10"))


def test_after_original_cutoff_requires_confirmation(env):
    env.before[4,1] = dict(before(ready=False), deadlines={1:"10:20"})
    daily.run(at("09:45"))
    env.before[4,1] = before()
    record = daily.run(at("10:05"))["venues"][0]["races"][0]
    assert record["live_update_failed"] and not record["live"]
    env.before[4,1] = dict(before(), deadlines={1:"10:20"})
    recovered = daily.run(at("10:12"))["venues"][0]["races"][0]
    assert recovered["live"] and not recovered.get("live_update_failed")
