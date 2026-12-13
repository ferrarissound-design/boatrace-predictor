"""比較レポートを確認後、改善した着順だけにモーター補正を導入する。"""
import hashlib
import json
from pathlib import Path

from boatrace.config import DATA


def select(report):
    out = {}
    for kind, variant in (("pre", "both"), ("live", "first")):
        d = report[kind]
        base, new = d["metrics"]["base"], d["metrics"][variant]
        if (new["log_loss"] >= base["log_loss"] or new["roi_pct"] <= base["roi_pct"]
                or d["vs_base"][variant]["delta_day_bootstrap_95"][0] <= 0
                or d["first"]["new"]["loss"] >= d["first"]["base"]["loss"]):
            raise ValueError(f"{kind}の改善を確認できません")
        out[kind] = dict(features=d["features"], weights=d["weights"][:3 if variant == "both" else 1])
    return out


if __name__ == "__main__":
    import sys
    report = json.loads(Path(sys.argv[1]).read_text())
    model = select(report)
    model["training_start"] = report["start"]
    model["validation_start"] = report["split"]
    model["base"] = {name: hashlib.sha256((DATA / name).read_bytes()).hexdigest()
                     for name in ("model.json", "places_model.json", "gbm_pre.json", "gbm_live.json")}
    (DATA / "motor_model.json").write_text(json.dumps(model, indent=2, allow_nan=False) + "\n")
