"""時系列比較を確認後、検証した直前補正を明示的に導入する。"""
import argparse
import json
from pathlib import Path

from boatrace.config import DATA
from boatrace.live_boost import load_boost

STAGES = {"first": ("first",), "places": ("second", "third"), "both": ("first", "second", "third")}


def check_metrics(report, variant):
    first = report["first"]
    if "first" in STAGES[variant]:
        if first["first"]["hits"] <= first["base"]["hits"] or first["first"]["loss"] >= first["base"]["loss"]:
            raise ValueError("1着の的中数・対数損失を確認してください")
    tri = report["metrics"]
    if tri[variant]["hits"] <= tri["base"]["hits"] or tri[variant]["log_loss"] >= tri["base"]["log_loss"]:
        raise ValueError("3連単の的中数・対数損失を確認してください")


def install(folder, variant, dest):
    report = json.loads((folder / "live_report.json").read_text())
    model = json.loads((folder / "live_candidate.json").read_text())
    check_metrics(report, variant)
    if model["training"] != [report["train"][0], report["valid"][1]]:
        raise ValueError("学習期間が一致しません")
    model["trees"] = {name: model["trees"][name] for name in STAGES[variant]}
    tmp = dest / "gbm_live.tmp"
    try:
        tmp.write_text(json.dumps(model, indent=2, allow_nan=False) + "\n")
        if not load_boost(dest, tmp):
            raise ValueError("補正と基準モデルが一致しません")
        tmp.replace(dest / "gbm_live.json")
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("variant", choices=STAGES)
    args = parser.parse_args()
    install(args.folder, args.variant, DATA)
