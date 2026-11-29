"""Monte-Carlo backtest: in-transit order arrival timing and service-level accounting."""
from skill_sim import SimRequest, inventory_monte_carlo


def _zero_demand(days):
    return [0.0] * days


def test_order_arrives_after_lead_time_not_immediately():
    """Order placed on the review day (day 0) must land in stock exactly LT days later."""
    result = inventory_monte_carlo(SimRequest(
        sim_days=30, initial_stock=50, review_cycle=7, order_up_to=100,
        lt_mean=2, lt_std=0,                    # deterministic 2-day lead time
        demand_seq=_zero_demand(30),            # no consumption at all
        hold_cost=0.2, stockout_cost=20.0, sku_id="TEST-ARRIVAL",
    ))
    # days 0-1 hold 50 units, days 2-29 hold 100 units (order of 50 arrives on day 2)
    assert result["avg_inventory"] == 96.67  # (2*50 + 28*100)/30, rounded to 2 decimals
    assert result["total_stockout_cost"] == 0.0
    assert result["service_level"] == 1.0


def test_orders_only_placed_on_review_days():
    """With a 7-day review cycle the stock level must stay flat between reviews."""
    result = inventory_monte_carlo(SimRequest(
        sim_days=21, initial_stock=100, review_cycle=7, order_up_to=0,  # never reorder
        lt_mean=1, lt_std=0, demand_seq=_zero_demand(21),
        hold_cost=0.2, stockout_cost=20.0, sku_id="TEST-NOREORDER",
    ))
    # No order ever placed: 100 units held for the whole horizon
    assert result["avg_inventory"] == 100.0


def test_stockout_penalty_and_service_level_accounting():
    """10 units/day consumption with no replenishment: stockouts must be charged."""
    result = inventory_monte_carlo(SimRequest(
        sim_days=10, initial_stock=50, review_cycle=7, order_up_to=0,
        lt_mean=1, lt_std=0, demand_seq=[10.0] * 10,
        hold_cost=0.2, stockout_cost=20.0, sku_id="TEST-STOCKOUT",
    ))
    assert result["service_level"] < 1.0
    assert result["total_stockout_cost"] > 0.0
    assert result["total_cost"] == result["total_hold_cost"] + result["total_stockout_cost"]


def test_deterministic_given_the_same_seed():
    """Same input sequence must yield identical metrics (np.random.seed(42))."""
    kwargs = dict(
        sim_days=60, initial_stock=80, review_cycle=7, order_up_to=120,
        lt_mean=5, lt_std=1, hold_cost=0.2, stockout_cost=20.0,
        demand_mean=40.0, demand_std=8.0, sku_id="TEST-DETERMINISM",
    )
    assert inventory_monte_carlo(SimRequest(**kwargs)) == inventory_monte_carlo(SimRequest(**kwargs))


def test_external_demand_sequence_takes_priority():
    """When demand_seq is provided, demand_mean/std are ignored."""
    result = inventory_monte_carlo(SimRequest(
        sim_days=5, initial_stock=0, review_cycle=7, order_up_to=0,
        lt_mean=1, lt_std=0, demand_seq=[3.0] * 5, demand_mean=999.0, demand_std=999.0,
        hold_cost=0.2, stockout_cost=10.0, sku_id="TEST-SEQ-PRIORITY",
    ))
    assert result["total_stockout_cost"] == 3.0 * 5 * 10.0
