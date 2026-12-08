"""再学習ワークフローの補助（公式サイトにはアクセスしない）。

  python scripts/retrain_check.py last-day 2026-12-05   キャッシュに K・B が両方そろって続いている最後の日
  python scripts/retrain_check.py setsu                  番組表の今節成績と、成績から作った今節成績の一致率
  python scripts/retrain_check.py as-of OLD_RACER_ST     新しい racer_st.json が古いものより前に戻っていないか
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


def as_of(old: str) -> None:
    o = json.loads(Path(old).read_text())["as_of"]
    for name in ("racer_st.json", "racer_form.json"):
        n = json.loads((ROOT / "site" / "data" / name).read_text())["as_of"]
        print(name, "as_of", o, "→", n)
        if n < o:
            sys.exit(f"{name} が前の日付に戻る（{o} → {n}）。取り込みの最終日を確認")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "last-day":
        print(last_day(sys.argv[2]))
    elif cmd == "setsu":
        setsu()
    elif cmd == "as-of":
        as_of(sys.argv[2])
    else:
        sys.exit(__doc__)
