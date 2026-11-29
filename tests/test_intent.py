"""Intent router: pure classification layer (no business computation, no database)."""
from intent import classify_intent


def test_weather_chitchat_is_rejected():
    assert classify_intent("今天天气怎么样")["task_type"] == "off_topic"


def test_empty_input_triggers_clarification():
    route = classify_intent("   ")
    assert route["task_type"] == "ambiguous" and route.get("clarify")


def test_business_concept_lookup_routes_to_explain():
    route = classify_intent("调参是什么意思")
    assert route["task_type"] == "explain" and route["term"]


def test_nl_lock_command_routes_to_constraint():
    route = classify_intent("锁定SKU-003两天")
    assert route["task_type"] == "constraint"
    assert route["action"] == "lock" and route["sku_id"] == "SKU-003"


def test_run_round_command():
    assert classify_intent("跑一轮优化")["task_type"] == "run_round"


def test_colloquial_bare_number_maps_to_sku_diagnosis():
    """「说一下06目前的状况」→ SKU-006 单点诊断，而不是拒绝。"""
    route = classify_intent("说一下06目前的状况")
    assert route["task_type"] == "diagnose" and route["sku_id"] == "SKU-006"


def test_inventory_keyword_without_sku_routes_to_report():
    assert classify_intent("库存整体情况怎么样了")["task_type"] == "report"
