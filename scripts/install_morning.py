"""検証レポートを確認した候補だけを明示的に導入する。"""
import argparse
import json
from pathlib import Path

from boatrace.compare_gbm import candidate
from boatrace.config import DATA
from boatrace.morning import Morning


def install(folder, dest):
    report = json.loads((folder / "gbm_report.json").read_text())
    model = json.loads((folder / "gbm_candidate.json").read_text())
    if model["name"] != candidate(report) or model["training"] != [report["train"][0], report["validation"][1]]:
        raise ValueError("検証結果と候補が一致しません")
    through = model["training"][1]
    path = dest / "racer_course.json"
    state = dict(through=through, totals=model.pop("totals"), days=[])
    if path.exists():
        old = json.loads(path.read_text())
        if old["through"] > through or any(day > through for day in old["days"]):
            raise ValueError("既存のコース成績が学習最終日より新しいため更新を中止します")
    tmp = dest / "gbm_pre.tmp"
    tmp.write_text(json.dumps(model, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    loaded = Morning(tmp, state)
    if loaded.tree.num_feature() != len(model["features"]) or (model["name"] == "gbm_course" and not state["totals"]):
        raise ValueError("学習データを確認してください")
    path.write_text(json.dumps(state, separators=(",", ":")))
    tmp.replace(dest / "gbm_pre.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    install(parser.parse_args().folder, DATA)
