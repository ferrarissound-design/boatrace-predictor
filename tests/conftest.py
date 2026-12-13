"""テスト用の共通部品。公式サイトには一切アクセスしない（取得関数はすべて差し替える）。"""
import datetime as dt
import itertools
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JST = dt.timezone(dt.timedelta(hours=9))
DATE = "2026-12-06"


def at(hhmm: str, date: str = DATE) -> dt.datetime:
    h, m = map(int, hhmm.split(":"))
    return dt.datetime.fromisoformat(date).replace(hour=h, minute=m, tzinfo=JST)


def boat(waku, toban=None, cls="B1", win=5.0):
    return dict(waku=waku, toban=toban or 4000 + waku, name=f"選手{waku}", age=30, branch="東京",
                weight=52, cls=cls, nat_win=win + (6 - waku) * 0.2, nat_2r=30.0, loc_win=win,
                loc_2r=30.0, motor_no=10 + waku, motor_2r=35.0, boat_no=20 + waku, boat_2r=33.0)


def program(date=DATE, jcd=4, deadlines=("10:00", "10:30", "11:00")):
    """parse_b の戻り値の形（レース・出走）"""
    races, entries = [], []
    for i, d in enumerate(deadlines, start=1):
        races.append(dict(date=date, jcd=jcd, rno=i, title="テスト杯", day=1, grade="一般",
                          race_name="予選", distance=1800, fixed_course=False, deadline=d))
        for w in range(1, 7):
            e = boat(w)
            e.update(date=date, jcd=jcd, rno=i)
            entries.append(e)
    return races, entries


def results(date=DATE, jcd=4, n=3, order=(1, 2, 3), refund_waku=None):
    """parse_k の戻り値の形（払戻・着順）"""
    a, b, c = order
    pay = dict(win=[dict(combo=str(a), yen=150, pop=1)],
               place=[dict(combo=str(a), yen=110, pop=1), dict(combo=str(b), yen=200, pop=3)],
               exacta=[dict(combo=f"{a}-{b}", yen=500, pop=2)],
               quinella=[dict(combo=f"{min(a, b)}-{max(a, b)}", yen=300, pop=2)],
               trifecta=[dict(combo=f"{a}-{b}-{c}", yen=1500, pop=4)])
    races, entries = [], []
    for r in range(1, n + 1):
        races.append(dict(date=date, jcd=jcd, rno=r, pay=pay))
        rank = {a: 1, b: 2, c: 3}
        k = 4
        for w in range(1, 7):
            f = rank.get(w)
            if f is None:
                f, k = k, k + 1
            code = "K0" if refund_waku == w else f"{f:02d}"
            entries.append(dict(date=date, jcd=jcd, rno=r, waku=w, toban=4000 + w,
                                finish_code=code, finish=None if code == "K0" else f,
                                st=0.15, st_flag=None))
    return races, entries


def before(ready=True, scratched=(), subs=None):
    """beforeinfo の戻り値の形"""
    subs = subs or {}
    boats = {}
    c = 1
    for w in range(1, 7):
        sc = w in scratched
        boats[w] = dict(toban=subs.get(w, 4000 + w), exhibition=None if (sc or not ready) else 6.80 + w * 0.01,
                        weight=52.0, tilt=0.0, scratched=sc)
        if ready and not sc:
            boats[w]["course"] = c
            boats[w]["ex_st"] = 0.15
            c += 1
    racing = [b for b in boats.values() if not b["scratched"]]
    return dict(boats=boats, weather=dict(as_of="1R", wind=2.0, wave=2.0, weather="晴"),
                ready=ready and all(b["exhibition"] for b in racing))


def odds_table(rate=0.75, updated="09:35"):
    """live.odds の戻り値の形。どの組も「当たる確率が均等なら払戻率 rate」になるオッズ"""
    w = [str(i) for i in range(1, 7)]
    j = lambda t: "-".join(t)
    return dict(win={x: rate * 6 for x in w}, place={x: rate * 3 for x in w},
                exacta={j(t): rate * 30 for t in itertools.permutations(w, 2)},
                quinella={j(t): rate * 15 for t in itertools.combinations(w, 2)},
                trifecta={j(t): rate * 120 for t in itertools.permutations(w, 3)},
                updated=updated)


class Fake:
    """公式サイトの代わり。各テストで中身を書き換える"""

    def __init__(self):
        self.b_text = "B"          # read_text("B") の戻り値。None=404、例外インスタンスなら送出
        self.k_text = None
        self.program = program()
        self.results = results()
        self.pay_grades = {4: "一般"}
        self.pay_results = {}
        self.pay_error = None
        self.before = {}           # (jcd, rno) -> dict または例外
        self.racelist = {}         # (jcd, rno) -> dict または例外
        self.odds = {}             # (jcd, rno) -> dict または例外。無ければ締切後扱い（使わない）
        self.on_odds = None        # odds 呼び出し時のフック
        self.calls = []
        self.on_before = None      # beforeinfo 呼び出し時のフック

    def read_text(self, kind, d):
        self.calls.append(("read", kind, d.isoformat()))
        v = self.b_text if kind == "B" else self.k_text
        if isinstance(v, Exception):
            raise v
        return v

    def parse_b(self, text, date):
        if isinstance(self.program, Exception):
            raise self.program
        return self.program

    def parse_k(self, text, date):
        return self.results

    def pay(self, date):
        self.calls.append(("pay", date))
        if self.pay_error:
            raise self.pay_error
        return dict(grades=self.pay_grades, results=self.pay_results)

    def beforeinfo(self, date, jcd, rno):
        self.calls.append(("before", jcd, rno))
        if self.on_before:
            self.on_before()
        v = self.before.get((jcd, rno), before(ready=False))
        if isinstance(v, Exception):
            raise v
        return v

    def get_odds(self, date, jcd, rno):
        from boatrace import live
        self.calls.append(("odds", jcd, rno))
        if self.on_odds:
            self.on_odds()
        v = self.odds.get((jcd, rno))
        if v is None:
            raise live.OddsClosed("テスト: オッズなし")
        if isinstance(v, Exception):
            raise v
        return v

    def get_racelist(self, date, jcd, rno):
        self.calls.append(("racelist", jcd, rno))
        v = self.racelist.get((jcd, rno))
        if v is None:
            raise RuntimeError("HTTP 503")
        if isinstance(v, Exception):
            raise v
        return v


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """テストから公式サイトに取りに行かないように、通信そのものを止める"""
    from boatrace import http

    def blocked(url):
        raise AssertionError(f"テスト中に通信しようとした: {url}")
    monkeypatch.setattr(http, "_curl", blocked)
    # 再学習ワークフローは BOATRACE_OFFLINE=1 で動く。テストは各自で指定する
    monkeypatch.delenv("BOATRACE_OFFLINE", raising=False)


@pytest.fixture
def env(tmp_path, monkeypatch):
    from boatrace import download
    monkeypatch.setattr(download, "RAW", tmp_path / "cache" / "raw")
    from boatrace import daily, live, predict
    data = tmp_path / "data"
    data.mkdir()
    for f in ("model.json", "racer_st.json"):
        shutil.copy(ROOT / "site" / "data" / f, data / f)
    # 直近の調子（本番ではモデルと一緒に保存する）。無ければ空で用意する
    rf = ROOT / "site" / "data" / "racer_form.json"
    if rf.exists():
        shutil.copy(rf, data / "racer_form.json")
    else:
        (data / "racer_form.json").write_text(json.dumps(dict(as_of="2026-12-01", ema={})))
    monkeypatch.setattr(daily, "DATA", data)
    monkeypatch.setattr(daily, "WORK", tmp_path / "work")
    monkeypatch.setattr(daily, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(predict, "DATA", data)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    fake = Fake()
    monkeypatch.setattr(daily, "read_text", fake.read_text)
    monkeypatch.setattr(daily, "parse_b", fake.parse_b)
    monkeypatch.setattr(daily, "parse_k", fake.parse_k)
    monkeypatch.setattr(live, "pay", fake.pay)
    monkeypatch.setattr(live, "beforeinfo", fake.beforeinfo)
    monkeypatch.setattr(live, "racelist", fake.get_racelist)
    monkeypatch.setattr(live, "odds", fake.get_odds)
    fake.data = data
    fake.today = lambda: json.loads((data / "today.json").read_text())
    return fake
