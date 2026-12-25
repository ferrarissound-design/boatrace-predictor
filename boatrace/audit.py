"""締切前の予想を日別に追記し、前回公開したハッシュからの連続性を確認する。"""
import datetime as dt
import hashlib
import json
import math

from .config import JST


def uncertainty(p, refs):
    """1着分布の正規化エントロピーと本命艇の確率の幅。"""
    valid = [x for x in p if x > 0]
    entropy = -sum(x * math.log(x) for x in valid) / math.log(len(valid)) if len(valid) > 1 else 0
    first = p.index(max(p))
    values = [p[first]] + [q[first] for q in refs]
    return dict(entropy=round(min(1., max(0., entropy)), 4), boat=first+1,
                spread=round(max(values)-min(values), 4) if refs else None, models=len(values))


def encode(record):
    return json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(record):
    return hashlib.sha256(encode(record).encode()).hexdigest()


def projection(r):
    fields = {k: r.get(k) for k in (
        "jcd", "rno", "deadline", "hold", "pre_at", "live_at", "odds_at", "pre", "live",
        "pre_p", "live_p", "value_picks", "return_picks", "return_method", "model", "live_model",
        "confidence_pre", "confidence_live", "uncertainty", "trial")}
    # 既存記録にはキー自体がない。空欄の追加で旧形式の照合を壊さない。
    for key in ("tri_v1", "win_blend_v1", "program_missing", "hit_challenger_v1"):
        if r.get(key):
            fields[key] = r[key]
    return fields


def deadline(date, time):
    h, m = map(int, time.split(":"))
    return dt.datetime.fromisoformat(date).replace(tzinfo=JST) + dt.timedelta(hours=h, minutes=m)


def read(folder, batch, on_entry=None):
    path = folder / (batch["date"] + ".jsonl")
    head = None
    latest = {}
    if path.exists():
        with path.open() as f:
            for line in f:
                entry = json.loads(line)
                r = entry["prediction"]
                if (entry["prev"] != head or entry["date"] != batch["date"]
                        or dt.datetime.fromisoformat(entry["at"]) >= deadline(batch["date"], r["deadline"])):
                    raise ValueError("予想履歴の順序または時刻が不正")
                head = digest(entry)
                latest[r["jcd"], r["rno"]] = r
                if on_entry:
                    on_entry(head, latest, dt.datetime.fromisoformat(entry["at"]))
    if batch.get("audit_head") != head:
        raise ValueError("予想履歴のハッシュ不一致")
    return latest


def append(folder, batch, now):
    latest = read(folder, batch)
    head = batch.get("audit_head")
    lines = []
    late = []
    for race in batch["races"]:
        r = projection(race)
        key = (r["jcd"], r["rno"])
        if latest.get(key) == r:
            continue
        if not r["deadline"] or now >= deadline(batch["date"], r["deadline"]):
            if key in latest:
                late.append(list(key))
            continue
        entry = dict(date=batch["date"], at=now.isoformat(), prev=head, prediction=r)
        head = digest(entry)
        lines.append(encode(entry))
    if lines:
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / (batch["date"] + ".jsonl")).open("a") as f:
            f.write("\n".join(lines) + "\n")
    return head, late


def verify(folder, batch):
    latest = read(folder, batch)
    current = {(r["jcd"], r["rno"]): projection(r) for r in batch["races"]}
    for key in batch.get("audit_late", []):
        latest.pop(tuple(key), None)
    if len(current) != len(batch["races"]) and latest:
        raise ValueError("照合待ちに重複レースがあります")
    if any(current.get(k) != r for k, r in latest.items()):
        raise ValueError("照合待ちの予想が締切前の保存内容と異なります")
    return set(latest)


if __name__ == "__main__":
    import argparse
    from .config import DATA

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("date", type=dt.date.fromisoformat)
    parser.add_argument("head", help="保存済みの audit_head（SHA-256）")
    args = parser.parse_args()
    records = read(DATA / "audit", dict(date=str(args.date), audit_head=args.head))
    print(f"{args.date} 検証済み {len(records)}レース")
