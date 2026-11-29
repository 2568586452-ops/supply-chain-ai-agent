import numpy as np
from pydantic import BaseModel, Field
from typing import List, Optional


class SimRequest(BaseModel):
    sim_days: int = Field(description="回测总天数")
    initial_stock: float = Field(description="初始库存")
    review_cycle: float = Field(description="盘点周期(天)")
    order_up_to: float = Field(description="目标库存上限S，定期盘点策略")
    lt_mean: float = Field(description="提前期均值")
    lt_std: float = Field(description="提前期标准差")

    # 双分支：二选一
    demand_seq: Optional[List[float]] = Field(default=None, description="【可选】外部传入需求序列，长度必须等于sim_days，优先级更高")
    demand_mean: Optional[float] = Field(default=None, description="【可选】日均需求均值，demand_seq为空时生效")
    demand_std: Optional[float] = Field(default=None, description="【可选】日均需求标准差，demand_seq为空时生效")

    hold_cost: float = Field(description="单位每日持有成本")
    stockout_cost: float = Field(description="单位缺货惩罚成本")
    sku_id: Optional[str] = Field(default=None, description="【可选】SKU编号，用于日志/数据库标记")


def inventory_monte_carlo(req: SimRequest):
    np.random.seed(42)
    # 分支逻辑：优先外部序列；没有则正态生成
    if req.demand_seq is not None:
        if len(req.demand_seq) != req.sim_days:
            raise ValueError("demand_seq长度必须等于sim_days")
        daily_demand_list = [max(0.0, x) for x in req.demand_seq]
    else:
        if req.demand_mean is None or req.demand_std is None:
            raise ValueError("demand_seq为空时，demand_mean、demand_std必填")
        daily_demand_list = [
            max(0.0, np.random.normal(req.demand_mean, req.demand_std))
            for _ in range(req.sim_days)
        ]

    stock = req.initial_stock
    total_hold = 0.0
    total_stockout = 0.0
    stockout_days = 0
    pending_order_qty = 0
    pending_order_arrive_day = -1

    for day in range(req.sim_days):
        daily_demand = daily_demand_list[day]
        # 订单到货
        if pending_order_arrive_day == day:
            stock += pending_order_qty
            pending_order_qty = 0
            pending_order_arrive_day = -1

        # 扣减需求
        if stock >= daily_demand:
            stock -= daily_demand
        else:
            stockout = daily_demand - stock
            total_stockout += stockout * req.stockout_cost
            stock = 0
            stockout_days += 1

        total_hold += stock * req.hold_cost

        # 定期盘点补货
        if day % req.review_cycle == 0 and pending_order_arrive_day < 0:
            lt = max(0, np.random.normal(req.lt_mean, req.lt_std))
            arrive_day = day + int(np.ceil(lt))
            order_qty = max(0, req.order_up_to - stock)
            if order_qty > 0:
                pending_order_qty = order_qty
                pending_order_arrive_day = arrive_day

    service_level = 1.0 - (stockout_days / req.sim_days)
    return {
        "service_level": round(service_level, 4),
        "avg_inventory": round(total_hold / req.hold_cost / req.sim_days, 2),
        "total_hold_cost": round(total_hold, 2),
        "total_stockout_cost": round(total_stockout, 2),
        "total_cost": round(total_hold + total_stockout, 2)
    }
