"""GitHub Actionsのコミット処理とPages成功時刻を照合。API応答は再利用する。"""
import datetime as dt
import json
import subprocess
import time
from pathlib import Path

CACHE = Path("work/deploy")
START = "2026-12-05"
END = "2026-12-14"


def api(key, route):
    path = CACHE / (key + ".json")
    if not path.exists():
        for attempt in range(3):
            try:
                data = subprocess.check_output(["gh","api","repos/{owner}/{repo}/actions/"+route])
                json.loads(data)
                path.write_bytes(data)
                break
            except (subprocess.CalledProcessError, ValueError):
                time.sleep(2**attempt)
    return json.loads(path.read_bytes())


def jobs():
    CACHE.mkdir(exist_ok=True, parents=True)
    for i in range(1, 20):
        runs = api(f"list-{i}", f"workflows/daily.yml/runs?branch=main&per_page=100&created={START}..{END}&page={i}")["workflow_runs"]
        for run in runs:
            if run["conclusion"] not in ("success", "failure"):
                continue
            for attempt in range(1, run["run_attempt"]+1):
                key = f'{run["id"]}-{attempt}'
                data = api(key, f'runs/{run["id"]}/attempts/{attempt}/jobs')
                for job in data["jobs"]:
                    if job["steps"]:
                        yield key, job["steps"]
        if len(runs) < 100:
            break


def matched():
    commits = subprocess.check_output(["git", "log", "--first-parent", "origin/main",
        "--format=%H %ct", "--author=github-actions", "--", "site/data/today.json"], text=True)
    stamps = [(sha, int(t)) for sha, t in (line.split() for line in commits.splitlines())]
    for run, steps in jobs():
        pushed = [s for s in steps if "コミット" in s["name"] and s["conclusion"] == "success"]
        deployed = [s for s in steps if "actions/deploy-pages@" in s["name"] and s["conclusion"] == "success"]
        if len(pushed) != 1 or len(deployed) != 1:
            continue
        def stamp(key):
            return dt.datetime.fromisoformat(pushed[0][key]).timestamp()
        options = [sha for sha,t in stamps if stamp("started_at") <= t <= stamp("completed_at")]
        if len(options) == 1 and deployed[0]["completed_at"] >= pushed[0]["completed_at"]:
            yield dict(commit=options[0], run=run, at=deployed[0]["completed_at"])


if __name__ == "__main__":
    rows = sorted(matched(), key=lambda x: x["at"])
    (CACHE / "confirmed.json").write_text(json.dumps(rows))
    print(len(rows))
