"""データのコミット・push（scripts/commit_data.sh）のテスト。手元に作った git リポジトリだけを使う。"""
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "commit_data.sh"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repos(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))             # 利用者の git 設定を使わない
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    a = tmp_path / "a"
    git(tmp_path, "clone", "-q", str(remote), str(a))
    git(a, "config", "user.email", "t@example.com")
    git(a, "config", "user.name", "t")
    git(a, "checkout", "-q", "-b", "main")
    write(a, {"attempted_at": "16:30"})
    git(a, "add", ".")
    git(a, "commit", "-q", "-m", "base")
    git(a, "push", "-q", "origin", "main")
    base = git(a, "rev-parse", "HEAD").strip()
    b = tmp_path / "b"
    git(tmp_path, "clone", "-q", str(remote), str(b))
    return a, b, base


def write(repo, obj):
    p = repo / "site" / "data" / "today.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj))


def run(repo):
    env = dict(os.environ, PUSH_RETRY_WAIT="0")
    return subprocess.run(["bash", str(SCRIPT), "main"], cwd=repo, env=env, capture_output=True, text=True)


def test_push_on_top_of_other_change(repos):
    """実行中に別のワークフローが別のファイル（着順別係数など）を push していても、重ねて push できる"""
    a, b, _ = repos
    (a / "site" / "data" / "places_model.json").write_text("{}")
    git(a, "add", ".")
    git(a, "commit", "-q", "-m", "places")
    git(a, "push", "-q", "origin", "main")
    write(b, {"attempted_at": "16:40"})
    r = run(b)
    assert r.returncode == 0, r.stderr
    assert json.loads(git(b, "show", "origin/main:site/data/today.json")) == {"attempted_at": "16:40"}
    assert git(b, "show", "origin/main:site/data/places_model.json") == "{}"


def test_conflict_fails_and_leaves_valid_json(repos):
    """再実行のように古いコミットから始めて衝突した時：失敗にして、衝突マーカーを残さない"""
    a, b, base = repos
    write(a, {"attempted_at": "16:38"})
    git(a, "commit", "-q", "-am", "data 16:38")
    git(a, "push", "-q", "origin", "main")
    git(b, "checkout", "-q", base)
    git(b, "checkout", "-q", "-B", "main")
    write(b, {"attempted_at": "16:40"})
    r = run(b)
    assert r.returncode == 1
    assert "push できませんでした" in r.stdout
    assert json.loads((b / "site" / "data" / "today.json").read_text()) == {"attempted_at": "16:40"}
    assert not (b / ".git" / "rebase-merge").exists()


def test_nothing_to_commit(repos):
    _, b, _ = repos
    r = run(b)
    assert r.returncode == 0 and "変更なし" in r.stdout
