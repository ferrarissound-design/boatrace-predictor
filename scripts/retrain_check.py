"""再学習ワークフローの補助（公式サイトにはアクセスしない）。

  python scripts/retrain_check.py last-day 2026-12-05   キャッシュに K・B が両方そろって続いている最後の日
  python scripts/retrain_check.py setsu                  番組表の今節成績と、成績から作った今節成績の一致率
  python scripts/retrain_check.py as-of OLD_RACER_ST     新しい racer_st.json が古いものより前に戻っていないか
  python scripts/retrain_check.py catch-up OLD_RACER_ST  取り込みの最終日が古い racer_st.json より前の時、
      平均STは毎日更新してきた古い racer_st.json を残し、直近の調子（racer_form.json）は
      キャッシュにある競走成績（K）で古い racer_st.json の日付まで1日ずつ追いつかせる
      （公式サイトには取りに行かない。K が無い日で止まり、残りの日を表示する）
"""
import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def last_day(start: str) -> str:
    from boatrace.config import JST
    from boatrace.download import lzh_path
    d = dt.date.fromisoformat(start)
    yesterday = dt.datetime.now(JST).date() - dt.timedelta(days=1)
    last = d - dt.timedelta(days=1)
    while d <= yesterday and lzh_path("K", d).exists() and lzh_path("B", d).exists():
        last, d = d, d + dt.timedelta(days=1)
    return last.isoformat()


def setsu() -> None:
    import pandas as pd
    from boatrace.config import WORK
    from boatrace.features import setsu_form
    R = pd.read_parquet(WORK / "races.parquet")
    E = pd.read_parquet(WORK / "entries.parquet")
    t = E[["date", "jcd", "rno"]].merge(R[["date", "jcd", "rno", "title"]], how="left",
                                        on=["date", "jcd", "rno"])["title"]
    p, n = setsu_form(E.assign(title=t.fillna("").to_numpy()))
    same_n = (n.to_numpy() == E["setsu_n"].to_numpy())
    same_p = ((p.isna() & E["setsu_pts"].isna()) | (p - E["setsu_pts"]).abs().lt(1e-9)).to_numpy()
    rate = float((same_n & same_p).mean())
    print(f"今節成績の一致率 {rate:.4%}（{len(E):,} 艇。番組表の欄 vs 成績から作った値）")
    # 節タイトルの変わり目・前検日などで少しずれうるが、大きくずれたら列の位置がおかしい
    if rate < 0.95:
        sys.exit("番組表の今節成績が成績と合わない")


def as_of(old: str, old_form: str | None = None) -> None:
    o_st = json.loads(Path(old).read_text())["as_of"]
    o_fm = json.loads(Path(old_form).read_text())["as_of"] if old_form and Path(old_form).exists() else o_st
    for name, o in (("racer_st.json", o_st), ("racer_form.json", o_fm)):
        n = json.loads((ROOT / "site" / "data" / name).read_text())["as_of"]
        print(name, "as_of", o, "→", n)
        if n < o:
            sys.exit(f"{name} が前の日付に戻る（{o} → {n}）。取り込みの最終日を確認")


def catch_up(old: str, old_form: str | None = None) -> None:
    import os
    import shutil
    from boatrace.download import read_text
    from boatrace.features import update_form_ema
    from boatrace.parse import parse_k
    os.environ.setdefault("BOATRACE_OFFLINE", "1")
    data = ROOT / "site" / "data"
    target = json.loads(Path(old).read_text())["as_of"]
    st = json.loads((data / "racer_st.json").read_text())
    if st["as_of"] < target:
        shutil.copy(old, data / "racer_st.json")
        print(f"racer_st.json: 毎日更新してきたもの（{target} まで）を残す（学習データは {st['as_of']} まで）")
    fp = data / "racer_form.json"
    fm = json.loads(fp.read_text())
    d = dt.date.fromisoformat(fm["as_of"]) + dt.timedelta(days=1)
    while d.isoformat() <= target:
        try:
            tk = read_text("K", d)
        except Exception as e:  # オフラインでキャッシュに無い
            print(f"racer_form.json: {d} の競走成績がキャッシュに無いので {fm['as_of']} で止める（{e}）")
            break
        if tk is not None:  # 開催のない日（ファイルなし）は飛ばす
            _, entries = parse_k(tk, d.isoformat())
            update_form_ema(fm["ema"], [(e["jcd"], e["rno"], e["waku"], e["toban"], e["finish_code"],
                                         e["finish"]) for e in entries])
        fm["as_of"] = d.isoformat()
        d += dt.timedelta(days=1)
    if fm["as_of"] < target and old_form and Path(old_form).exists():
        prev_fm = json.loads(Path(old_form).read_text())
        if prev_fm.get("as_of", "") > fm["as_of"]:
            fm = prev_fm
            print(f"racer_form.json: 毎日更新してきたもの（{fm['as_of']} まで）を残す")
    fp.write_text(json.dumps(fm, ensure_ascii=False))
    print(f"racer_form.json as_of {fm['as_of']}（目標 {target}）")
    if fm["as_of"] != target:
        print(f"::warning::racer_form.json が {fm['as_of']} まで。{target} まで追いつかせてから本番に入れること")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "last-day":
        print(last_day(sys.argv[2]))
    elif cmd == "setsu":
        setsu()
    elif cmd == "catch-up":
        catch_up(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    elif cmd == "as-of":
        as_of(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    else:
        sys.exit(__doc__)
