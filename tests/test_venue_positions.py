import numpy as np
import pytest

from boatrace.compare_venue_positions import ORDERS, apply_offsets, compare, cube, fit_offsets


def synthetic():
    # Uniform outcomes; training venue 1 strongly favors 1-2-3 after first place 1.
    p = np.full((150,120),1/120)
    v = np.ones(150,dtype=int)
    order = np.tile([0,1,2],(150,1))
    return p,v,order


def test_correction_favors_observed_pairs_and_keeps_first():
    p,v,y=synthetic()
    offsets=fit_offsets(p,v,y)
    out=apply_offsets(p,v,offsets)
    idx=np.flatnonzero((ORDERS==[0,1,2]).all(1))[0]
    assert np.all(out[:,idx]>p[:,idx])
    np.testing.assert_allclose(out.sum(1),1)
    np.testing.assert_allclose(cube(p).sum((2,3)),cube(out).sum((2,3)))
    # An unseen venue is exactly the neutral baseline.
    np.testing.assert_allclose(apply_offsets(p,np.full(150,2),offsets),p)


def test_fixed_six_and_conditional_metrics():
    p,v,y=synthetic()
    # Independent test with second/third changes.
    offsets=fit_offsets(p,v,y)
    actual=np.tile([0,1,2],(40,1))
    actual[20:]=[0,2,1]
    report=compare(p[:40],v[:40],actual,np.repeat(["d1","d2","d3","d4","d5"],8),offsets)
    assert report["races"]==40 and report["days"]==5
    assert report["tri_loss"]["candidate"]<report["tri_loss"]["current"]
    assert report["tri_hit"]["paired95"] is not None


def test_invalid_inputs_are_rejected():
    p,v,y=synthetic()
    with pytest.raises(ValueError):fit_offsets(p,np.zeros(len(p),dtype=int),y)
    with pytest.raises(ValueError):fit_offsets(p,v,y*0)
    with pytest.raises(ValueError):fit_offsets(p*0,v,y)


def test_real_pipeline_on_disjoint_synthetic_periods():
    from boatrace.compare_gbm import course_history
    from boatrace.compare_live_gbm import baseline, train_stages
    from boatrace.compare_venue_positions import predict_period
    from boatrace.features import form_ema
    from test_compare_features import synth

    races,entries=synth(days=42)
    entries["form"],_=form_ema(entries)
    tr=entries[entries.date < "2025-01-29"]
    cal=entries[(entries.date >= "2025-01-29") & (entries.date < "2025-02-05")]
    test=entries[entries.date >= "2025-02-05"]
    history=course_history(entries)
    first,places=baseline(tr)
    trees=train_stages(tr,history,first,places,3)
    p,v,o,d=predict_period(races,cal,history,first,places,trees)
    offsets=fit_offsets(p,v,o)
    q,vv,oo,dd=predict_period(races,test,history,first,places,trees)
    assert len(p)==len(q)==56
    assert d.max()<dd.min()
    assert compare(q,vv,oo,dd,offsets)["races"]==56
