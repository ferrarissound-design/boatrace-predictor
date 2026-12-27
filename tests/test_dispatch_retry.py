import subprocess

import pytest

from boatrace.dispatch_retry import BACKOFF, dispatch


DIAL_TIMEOUT = ('Post "https://api.github.com/repos/x/y/actions/workflows/daily.yml/dispatches": '
                'dial tcp 20.29.134.17:443: i/o timeout\n')


def invoke(results):
    calls, waits = [], []
    responses = iter(results)

    def run(command, **kwargs):
        calls.append((command, kwargs))
        result = next(responses)
        if isinstance(result, Exception):
            raise result
        return result

    ret = dispatch("x/y", "main", "true", "false", run=run, sleep=waits.append)
    return ret, calls, waits


def result(code, error=""):
    return subprocess.CompletedProcess([], code, stdout="", stderr=error)


def test_success_no_retry():
    ret, calls, waits = invoke([result(0)])
    assert ret == 0 and len(calls) == 1 and not waits
    assert calls[0][0] == ["gh", "api", "-X", "POST",
                          "repos/x/y/actions/workflows/daily.yml/dispatches",
                          "-f", "ref=main", "-f", "inputs[rush]=true", "-f", "inputs[wait_only]=false"]


def test_connect_timeout_then_success():
    ret, calls, waits = invoke([result(1, DIAL_TIMEOUT), result(0)])
    assert ret == 0 and len(calls) == 2 and waits == [BACKOFF[0]]
    assert calls[0] == calls[1]


def test_connect_timeout_exhausted():
    ret, calls, waits = invoke([result(1, DIAL_TIMEOUT)] * (len(BACKOFF) + 1))
    assert ret == 1 and len(calls) == len(BACKOFF) + 1 and waits == list(BACKOFF)


@pytest.mark.parametrize("error", ["gh: HTTP 401", "gh: HTTP 403", "gh: HTTP 502",
                                    'Post "https://api.github.com": EOF',
                                    'Post "https://api.github.com": context deadline exceeded',
                                    "read tcp 1:2->3:4: i/o timeout"])
def test_uncertain_or_permanent_failure_is_not_retried(error):
    ret, calls, waits = invoke([result(1, error)])
    assert ret == 1 and len(calls) == 1 and not waits


def test_subprocess_timeout_does_not_repost():
    ret, calls, waits = invoke([subprocess.TimeoutExpired(["gh"], 45)])
    assert ret == 1 and len(calls) == 1 and not waits
