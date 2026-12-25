import numpy as np
import pytest

from boatrace import compare_features, compare_gbm, train
from test_compare_features import synth


def set_finishes(entries, race, ranks):
    rows = entries.race_key.eq(race)
    entries.loc[rows, "finish"] = ranks
    entries.loc[rows, "finish_code"] = [f"{n:02d}" if n else "F" for n in ranks]


@pytest.mark.parametrize("kind", ["pre", "live"])
def test_single_winner_only_in_training_and_evaluation(kind):
    races, entries = synth(days=1, venues=(2,))
    entries["finish"] = entries.finish.astype("Int64")
    set_finishes(entries, races.race_key[0], [1, 1, 3, 4, 5, 6])
    set_finishes(entries, races.race_key[1], [None] * 6)
    # 2着同着は1着の学習に使える。欠場艇は除いて残りの艇だけを使う。
    set_finishes(entries, races.race_key[2], [2, 2, 1, 4, 5, 6])
    set_finishes(entries, races.race_key[3], [1, 2, 3, 4, 5, None])
    entries.loc[entries.index[-1], "finish_code"] = "K0"
    ctx = dict(vc={}, st_mean=.17)
    w, mu, sd, vc, n = train.fit_kind(entries, kind, .17, 1.)
    assert n == 2
    expected = [train.MULTIPLE_WINNERS, train.NO_WINNER, 2, 0]
    for frame in (entries, entries.iloc[::-1]):
        assert train.design(frame, kind, **ctx)[-1].tolist() == expected
        assert compare_features.tensor(frame, kind, (), ctx)[2].tolist() == expected
        report = train.evaluate(races, frame, kind, w, mu, sd, vc, .17)
        assert report["excluded_labels"] == {"no_winner": 1, "multiple_winners": 1}
        assert report["races"] == 2 and report["waku1_acc"] == .5
        assert sum(b["n"] for b in report["calibration"]) == 11
        assert all(r["races"] == 2 for r in report["roi"].values())
        assert np.isfinite(report["logloss"])

    tied = entries.iloc[:6]
    with pytest.raises(ValueError, match="1着が一意"):
        train.fit_kind(tied, kind, .17, 1.)
    with pytest.raises(ValueError, match="1着が一意"):
        train.evaluate(races, tied, kind, w, mu, sd, vc, .17)


def test_comparisons_skip_dead_heats_in_both_periods():
    races, entries = synth(days=24)
    for race in (races.race_key.iloc[0], races.race_key.iloc[-1]):
        set_finishes(entries, race, [1, 1, 3, 4, 5, 6])
    split = "2025-01-20"
    features = compare_features.run(races, entries, split, variants={"pre": [()]})["models"]["pre:base"]
    entries["form"] = compare_features.form_ema(entries)
    gbm = compare_gbm.run(races, entries, split, rounds=2)
    for report in (features, gbm):
        assert report["train_races"] == 19 * 8 - 1
        assert report["train_excluded_labels"] == report["excluded_labels"] == {
            "no_winner": 0, "multiple_winners": 1,
        }
    assert features["races"] == gbm["valid_races"] == gbm["places"]["races"] == 5 * 8 - 1
    assert all(m["races"] == 5 * 8 - 1 for m in gbm["models"].values())
