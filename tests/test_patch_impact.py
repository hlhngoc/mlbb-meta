import pytest

from mlbb_lab.modules.m2_patch_impact import DAYS, estimate


def series(offset, impact=0, shock=0):
    return {day: offset + 0.05 * day + (impact + shock if day > 0 else 0) for day in DAYS}


def test_m2_recovers_known_effect_and_removes_common_shock():
    treated = series(50, impact=3, shock=1)
    controls = [series(level, shock=1) for level in (46, 48, 52, 54)]
    its, did = estimate(treated, controls)
    assert its.effect == pytest.approx(4)
    assert its.slope == pytest.approx(0, abs=1e-10)
    assert did.effect == pytest.approx(3)
    assert did.n_controls == 4
    assert next(point for point in did.chart if point["day"] == 14)["event"] == pytest.approx(3)


def test_m2_placebo_and_missing_observations():
    controls = [series(level) for level in (46, 48, 52, 54)]
    its, did = estimate(series(50), controls)
    assert its.effect == pytest.approx(0, abs=1e-10)
    assert did.effect == pytest.approx(0, abs=1e-10)
    assert len(estimate(series(50), controls[:2])) == 1
    treated = series(50)
    del treated[-1]
    with pytest.raises(ValueError, match="Missing treated"):
        estimate(treated, controls)
