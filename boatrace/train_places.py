"""取り込み済みの全期間で本番用の着順モデル（朝・直前）を作る。1着係数とSTは変更しない。"""
import json
import numpy as np

from .compare_places import train
from .config import DATA, WORK
from .train import load


def _best_live_course() -> str:
    p = WORK / "places_report.json"
    if not p.exists():
        return "waku"
    try:
        m = json.loads(p.read_text()).get("live", {}).get("metrics", {})
        if m.get("live_places_actual", {}).get("log_loss", 99) < m.get("live_places_waku", {}).get("log_loss", 99):
            return "actual"
    except Exception:
        pass
    return "waku"


def _check_shapes(m: dict):
    for stage, n in (("second", 1), ("third", 2)):
        if np.shape(m[stage]["bias"]) != (n, 6, 6):
            raise ValueError("着順別係数の形式が不正です")
    if "pair_bias" in m["third"] and np.shape(m["third"]["pair_bias"]) != (6, 6, 6):
        raise ValueError("3艇展開係数の形式が不正です")


def main():
    _, entries, _ = load()
    lc = _best_live_course()
    model = train(entries, live_course=lc)
    model["training"] = [entries.date.min(), entries.date.max()]
    # 本番の1着分布には既存のモデルを使う。
    del model["first"]
    _check_shapes(model)
    _check_shapes(model["live"])
    out = DATA / "places_model.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(model, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(out)
    print(out, model["training"], model["place_races"], "レース", f"live_course={lc}")


if __name__ == "__main__":
    main()
