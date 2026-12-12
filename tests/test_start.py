from conftest import boat
from boatrace.predict import Predictor


def test_exhibition_delay_only_affects_live_and_is_bounded(env):
    pred = Predictor()
    boats = [dict(boat(i), course=i, exhibition=6.8) for i in range(1, 7) if i != 3]

    def forecast(st, kind="live"):
        return pred.race([dict(b, ex_st=st if b["waku"] == 1 else None) for b in boats], 4, kind)["p"]

    base = forecast(None)
    assert forecast(-0.1) == forecast(0.15) == base
    assert forecast(0.5, "pre") == forecast(None, "pre")
    late = forecast(0.40)
    assert late == forecast(0.90)
    assert late[0] < forecast(0.25)[0] < base[0]
    assert late[2] == 0
    assert abs(sum(late) - 1) < 0.001
