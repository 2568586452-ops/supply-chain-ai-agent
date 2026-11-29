"""Manual-constraint feasibility: clipped parameters must stay inside the feasible region."""
from manual import validate_param_feasible


def test_service_level_must_respect_global_hard_constraint():
    ok, note = validate_param_feasible("service_level", 0.50)
    assert not ok and "硬约束" in note


def test_service_level_100_percent_is_infeasible():
    """A 100% service level implies infinite safety stock — physically impossible."""
    assert not validate_param_feasible("service_level", 1.0)[0]
    assert not validate_param_feasible("service_level", 1.5)[0]


def test_service_level_at_global_floor_is_accepted():
    ok, note = validate_param_feasible("service_level", 0.90)
    assert ok and note == ""


def test_stock_parameter_accepted():
    assert validate_param_feasible("ss", 66.6)[0]
    assert validate_param_feasible("rop", 120.0)[0]
    assert validate_param_feasible("moq", 10)[0]


def test_rejects_unknown_param_key_and_non_numeric_value():
    assert not validate_param_feasible("magic_param", 1.0)[0]
    assert not validate_param_feasible("ss", "not-a-number")[0]
    assert not validate_param_feasible("ss", -5)[0]
    assert not validate_param_feasible("ss", 0)[0]
