import datetime as dt
import json

import pytest

from boatrace import refresh_watch as watch


@pytest.mark.parametrize("last,needed", [
    (None, True),
    ("2026-12-06T18:17:00Z", True),
    ("2026-12-13T18:16:59Z", True),
    ("2026-12-13T18:17:00Z", False),
    ("2026-12-14T00:10:00Z", False),
])
def test_check_only_dispatches_if_no_run(monkeypatch, last, needed):
    calls = []
    now = dt.datetime.fromisoformat("2026-12-13T21:05:00Z")

    def query(args, **kw):
        assert "branch=main" in args[-1]
        return json.dumps(dict(workflow_runs=[dict(created_at=last)] if last else []))

    monkeypatch.setattr(watch.subprocess, "check_output", query)
    monkeypatch.setattr(watch.subprocess, "run", lambda args, **kw: calls.append(args))
    assert watch.check(now) == needed
    assert not calls
    assert watch.check(now, dispatch=True) == needed
    assert len(calls) == int(needed)
    if calls:
        assert calls[0][-3:] == [watch.WORKFLOW + "/dispatches", "-f", "ref=main"]


def test_no_api_outside_monday_window(monkeypatch):
    monkeypatch.setattr(watch.subprocess, "check_output", lambda *a, **k: pytest.fail("unexpected API call"))
    for date in ("2026-12-14T05:59:00+09:00", "2026-12-15T06:05:00+09:00"):
        assert not watch.check(dt.datetime.fromisoformat(date), dispatch=True)
