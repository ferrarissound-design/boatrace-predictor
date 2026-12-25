"""締切前の最終公開版を当日の結果表示にも使用する。監査対象の予想は変更しない。"""
from . import audit, publication, review


def quick_hits(picks: dict, order: str) -> dict:
    o = order.split("-")
    srt = lambda s: "-".join(sorted(s.split("-")))
    return dict(
        win=any(p["combo"] == o[0] for p in picks["win"]),
        place=any(p["combo"] in o[:2] for p in picks["place"]),
        exacta=any(p["combo"] == "-".join(o[:2]) for p in picks["exacta"]),
        quinella=any(srt(p["combo"]) == srt("-".join(o[:2])) for p in picks["quinella"]),
        trifecta=any(p["combo"] == order for p in picks["trifecta"]),
    )


def windows(timing, finished):
    """各時点に公開されていた最後の版。未取得・保留でも結果があれば分母に入れる。"""
    out = {"n": len(finished)}
    for minute in review.MINUTES:
        live = odds = 0
        for key in finished:
            version = timing.snapshots.get(key, {}).get(minute)
            if not version or version[1].get("hold") or not version[1].get("live"):
                continue
            live += 1
            odds += int(bool(version[1].get("odds_at")))
        out[str(minute)] = dict(live=live, odds=odds)
    return out


def snapshot(release, current):
    """通常は公開時刻だけを付加。差がある場合は監査ログから買い目を分離する。"""
    if not release:
        return dict(state="missing")
    stamp, _, version = release
    info = dict(at=stamp.isoformat(timespec="seconds"))
    if version.get("hold"):
        if version.get("program_missing"):
            info["program_missing"] = True
        return dict(info, state="held")
    hit = version.get("live") or version.get("pre")
    if not hit:
        return dict(state="missing")
    if audit.projection(current) == version:
        return dict(info, state="same")
    return dict(info, **publication.rank_info(version), state="snapshot", hit=hit, live=bool(version.get("live")),
                p=version.get("live_p") or version.get("pre_p"),
                value_picks=version.get("value_picks"), return_picks=version.get("return_picks"),
                return_method=version.get("return_method"), odds_at=version.get("odds_at"),
                tri_v1=version.get("tri_v1"), win_blend_v1=version.get("win_blend_v1"))


def attach(today, batch, data, stats):
    """速報時点で結果のある各レースについて、前回までに確認済みの公開実績を復元。"""
    finished = {(v["jcd"], r["rno"]): r for v in today["venues"]
                for r in v["races"] if r.get("result")}
    if not finished:
        return
    # 復元できない場合も、未確認の取得版に公開済みの印を付けない。
    for race in finished.values():
        race["result"]["published"] = dict(state="missing")
    if not today.get("audit_head"):
        return
    timing = review.Timing()
    releases = publication.published(data, batch, timing)
    stats["issues"] = []
    stats["coverage"] = publication.coverage(batch, releases, finished, issues=stats["issues"])
    stats["windows"] = windows(timing, finished)
    current = {(r["jcd"], r["rno"]): r for r in batch["races"]}
    for key, race in finished.items():
        receipt = releases.get(key)
        shown = snapshot(receipt, current[key])
        if shown["state"] == "snapshot":
            hit = {bt: [dict(combo=c) for c in items] for bt, items in shown["hit"].items()}
            choices = dict(hits=hit, hits_value=shown["value_picks"], hits_return=shown["return_picks"])
            shown["scores"] = {k: quick_hits(picks, race["result"]["order"]) if picks else None
                               for k, picks in choices.items()}
        race["result"]["published"] = shown
