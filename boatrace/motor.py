"""モーターの直近成績。予想日の着順・実進入は使用しない。"""
import datetime as dt

import numpy as np
import pandas as pd

KEY = ["jcd", "motor_no", "date"]
SUMS = ["n", "top2", "residual", "ex", "ex_n"]
FEATURES = ["motor_top7", "motor_top30", "motor_adj7", "motor_adj30",
            "motor_trend", "motor_ex7", "motor_ex30"]


def daily_stats(entries):
    """同じレースの選手の全国勝率と実進入を基準に、着順の上振れを集計。"""
    e = entries[entries.motor_no.gt(0)].copy()
    race = [e.date, e.jcd, e.rno]
    valid = e.finish.between(1, 6) & e.course.between(1, 6)
    # 実進入ごとの基準着順。平均が3.5になるようにレース内で中心化。
    lane = e.course.map({1: 2., 2: 3., 3: 3.2, 4: 3.6, 5: 4.2, 6: 5.})
    ability = e.nat_win.where(e.nat_win.gt(0), 5.)
    expected = lane - .55 * ability
    diff = e.finish - expected
    e["residual"] = (diff.where(valid).groupby(race).transform("mean") - diff).where(valid, 0.)
    e["n"] = valid.astype(int)
    e["top2"] = (valid & e.finish.le(2)).astype(int)
    ex = e.exhibition.where(e.exhibition.between(6., 8.) & valid)
    e["ex"] = (ex.groupby(race).transform("mean") - ex).fillna(0.)
    e["ex_n"] = ex.notna().astype(int)
    return e.groupby(KEY, as_index=False).agg(dict(motor_2r="first", **{k: "sum" for k in SUMS}))


def windows(days):
    """場と番号の組ごとに当日を含めず7日・30日を集計。交換は番組表から推定。"""
    if days.empty:
        return pd.DataFrame(columns=KEY + FEATURES), 0
    d = days.sort_values(KEY).reset_index(drop=True)
    zero = d.motor_2r.eq(0)
    venue = zero.groupby([d.jcd, d.date]).agg(["size", "mean"])
    # 新モーターの2連率が節の途中まで一律0の場がある。0が多い期間の
    # 初日だけ一斉交換と推定する。12台未満の日は判定を保留する。
    enough = venue["size"] >= 12
    zero_period = venue.loc[enough, "mean"] >= .6
    start = zero_period & ~zero_period.groupby(level=0).shift(fill_value=False)
    reset = start.reindex(venue.index, fill_value=False)
    # 他のモーターだけが走った日の一斉交換も反映する。
    venue_day = pd.MultiIndex.from_frame(d[["jcd", "date"]])
    era = reset.groupby(level=0).cumsum().reindex(venue_day).to_numpy()
    prev = d.groupby(KEY[:2]).motor_2r.shift()
    change = zero & prev.gt(0)
    serial = change.groupby([d.jcd, d.motor_no]).cumsum()
    group = d.groupby([d.jcd, d.motor_no, era, serial], sort=False).ngroup()
    # グループをまたがない累積和の差。日付の間隔は暦日で数える。
    dates = pd.to_datetime(d.date).to_numpy(dtype="datetime64[D]").astype("int64")
    values = d[SUMS].to_numpy(float)
    sums = np.vstack((np.zeros(len(SUMS)), values.cumsum(axis=0)))
    starts = np.maximum.accumulate(np.where(group.ne(group.shift()), np.arange(len(d)), 0))
    timeline = group.to_numpy() * (int(np.ptp(dates)) + 32) + dates

    def total(n):
        left = np.maximum(starts, np.searchsorted(timeline, timeline - n))
        return pd.DataFrame(sums[:-1] - sums[left], columns=SUMS)

    week, month = total(7), total(30)
    older = month - week
    out = d[KEY].copy()
    for k, a in ((7, week), (30, month)):
        out[f"starts{k}"] = a.n.astype(int)
        out[f"hits{k}"] = a.top2.astype(int)
        out[f"motor_top{k}"] = (a.top2 - a.n / 3) / (a.n + 5)
        out[f"motor_adj{k}"] = a.residual / (a.n + 5)
        out[f"motor_ex{k}"] = a.ex / (a.ex_n + 5)
    out["motor_trend"] = (out.motor_adj7 - older.residual / (older.n + 5)).where(
        (week.n >= 2) & (older.n >= 2), 0.)
    return out, int(reset.sum())


def lookup(rows, table):
    return table.set_index(KEY)[FEATURES].reindex(pd.MultiIndex.from_frame(rows[KEY])).fillna(0).set_axis(rows.index)


def with_exhibition(history, rows):
    ex = rows.exhibition.where(rows.exhibition.between(6, 8))
    advantage = (ex.groupby(rows.race_key).transform("mean") - ex).fillna(0)
    return history.assign(motor_ex_interaction=history.motor_adj30 * advantage)


def cached_days(cache, date):
    """前日までの取得済みB・Kの組だけを使い、直近30日の日別集計を再利用する。"""
    from .download import lzh_path, read_text
    from .parse import parse_b, parse_k

    path = cache / "motor_days.parquet"
    end = dt.date.fromisoformat(date)
    start = end - dt.timedelta(days=30)
    parts, known = [], set()
    if path.is_file():
        days = pd.read_parquet(path)
        days = days[(days.date >= start.isoformat()) & (days.date < date)]
        parts.append(days)
        known.update(days.date)
    for i in range(30):
        d = start + dt.timedelta(days=i)
        if d.isoformat() in known or not all(lzh_path(k, d).is_file() for k in ("B", "K")):
            continue
        _, boats = parse_b(read_text("B", d), d.isoformat())
        _, finishes = parse_k(read_text("K", d), d.isoformat())
        if boats and finishes:
            rows = pd.DataFrame(boats).merge(pd.DataFrame(finishes).drop(columns=["motor_no", "boat_no"]),
                                              on=["date", "jcd", "rno", "waku", "toban"])
            parts.append(daily_stats(rows))
    if not parts:
        return None
    result = pd.concat(parts, ignore_index=True)
    if set(result.date) - known:
        cache.mkdir(parents=True, exist_ok=True)
        result.to_parquet(path, index=False)
    return result


def today_table(history, date, entries):
    """番組表にある場・番号だけに対して計算する。"""
    if history is None or history.empty or not entries:
        return {}
    if history.date.max() >= date:
        raise ValueError("モーター成績に当日以降のデータがあります")
    current = pd.DataFrame(entries)[["jcd", "motor_no", "motor_2r"]].assign(date=date)
    current = current[current.motor_no.gt(0)].drop_duplicates(KEY)
    current[SUMS] = 0.
    table, _ = windows(pd.concat([history, current], ignore_index=True))
    today = table[(table.date == date) & (table.starts30 > 0)]
    return {(r["jcd"], r["motor_no"]): r for r in today.to_dict("records")}


def describe(stats):
    if not stats:
        return None
    return dict(week=[stats["hits7"], stats["starts7"]], month=[stats["hits30"], stats["starts30"]],
                trend=round(stats["motor_trend"], 2) if stats["starts7"] >= 2
                and stats["starts30"] - stats["starts7"] >= 2 else None)


def corrections(df, table, model, kind):
    """各艇の1着への寄与と2・3着スコアの補正量。未観測艇はゼロ。"""
    history = pd.DataFrame([table.get((j, m), {}) for j, m in zip(df.jcd, df.motor_no)],
                           index=df.index, columns=FEATURES, dtype=float).fillna(0.)
    if kind == "live":
        history = with_exhibition(history, df)
    weights = np.asarray(model["weights"])
    x = history[model["features"]].to_numpy()
    return x @ weights[0], x @ weights[1:].T if len(weights) == 3 else None
