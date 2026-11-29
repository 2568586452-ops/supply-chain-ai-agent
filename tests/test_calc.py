"""Safety-stock math: z-value lookup and the sqrt(lead-time) scaling.

These are the two most error-prone spots in the calc skill — a wrong z or a
missing sqrt produces absurd (too small or infinitely large) inventory plans.
"""
import math

from scipy.stats import norm

from skill_calc import calc_rop, calc_safety_stock


def test_safety_stock_matches_closed_form():
    lt, sigma, service = 4.0, 10.0, 0.95
    expected_z = norm.ppf(service)
    expected = expected_z * sigma * math.sqrt(lt)
    result = calc_safety_stock(lt, service, sigma)
    assert result["safety_stock"] == pytest_approx(expected)
    assert result["z"] == pytest_approx(expected_z)


def test_safety_stock_scales_with_sqrt_of_lead_time():
    """Doubling the lead time must scale the buffer by sqrt(2), not by 2."""
    base = calc_safety_stock(4.0, 0.95, 10.0)["safety_stock"]
    doubled = calc_safety_stock(8.0, 0.95, 10.0)["safety_stock"]
    assert doubled == pytest_approx(base * math.sqrt(2))


def test_reorder_point_combines_demand_and_buffer():
    rop = calc_rop(avg_daily=20.0, lt=5.0, ss=30.0)
    assert rop["rop"] == pytest_approx(20.0 * 5.0 + 30.0)


def test_rejects_invalid_inputs():
    assert "err" in calc_safety_stock(0, 0.95, 10.0)          # lt must be > 0
    assert "err" in calc_safety_stock(4.0, 1.5, 10.0)         # service in (0.5, 1)
    assert "err" in calc_safety_stock(4.0, 0.2, 10.0)


def pytest_approx(value, rel=1e-3):
    class _Approx:
        def __eq__(self, other):
            return math.isclose(float(other), float(value), rel_tol=rel)

        def __repr__(self):
            return f"approx({value})"

    return _Approx()
