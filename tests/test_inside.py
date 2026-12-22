import numpy as np

from boatrace import daily, inside
from conftest import DATE


def test_only_final_valid_six_boat_predictions_are_used():
    p = [.4,.2,.1,.1,.1,.1]
    records = [dict(j=4,r=i,o="2-1-4" if i != 4 else None) for i in range(1,6)]
    releases = {(4,i):(None,None,dict(pre_p=p,live_p=p,hold=i==3)) for i in range(1,5)}
    releases[4,2][2]["live_p"] = [.5,.2,.1,.1,.1,0]
    source = inside.samples(records, releases)
    assert source["pre"] == [p+[1],p+[1]]
    assert source["live"] == [p+[1]]


def test_fit_uses_only_prior_days_and_separates_datasets(tmp_path):
    row = [.6,.1,.1,.08,.07,.05]
    def data(y):
        return dict(pre=[row+[y]]*50, live=[])
    past = {f"2026-12-0{d}":data(1) for d in (1,2,3)}
    assert not inside.evaluate(past, "2026-12-03", data(0))
    result = inside.evaluate(past, DATE, data(0))
    assert set(result)=={"pre"}
    r = result["pre"]
    assert r["train"]==150 and r["n"]==50 and r["losses"]==0
    assert np.isclose(r["base"]["error"],8)
    assert r["candidate"]["error"]>r["base"]["error"]
    for d in ["2026-10-25",DATE,"2026-12-07"]:
        past[d]=data(0)
    assert inside.evaluate(past, DATE, data(0)) == result
    daily.jsave(tmp_path/"2026-12.json",dict(days={d:dict(inside_samples=v) for d,v in past.items()}))
    assert sorted(inside.history(tmp_path,DATE))==["2026-12-01","2026-12-02","2026-12-03"]
