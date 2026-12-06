"""取り込み済みの全期間で本番用の着順モデルを作る。1着係数とSTは変更しない。"""
import json
import numpy as np

from .compare_places import train
from .config import DATA
from .train import load


def main():
    _, entries, _ = load()
    model = train(entries)
    model["training"] = [entries.date.min(), entries.date.max()]
    # 本番の1着分布には既存のモデルを使う。
    del model["first"]
    for stage, n in (("second", 1), ("third", 2)):
        if np.shape(model[stage]["bias"]) != (n, 6, 6):
            raise ValueError("着順別係数の形式が不正です")
    out = DATA / "places_model.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(model, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(out)
    print(out, model["training"], model["place_races"], "レース")


if __name__ == "__main__":
    main()
