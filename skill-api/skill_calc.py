# skill-api/skill_calc.py
import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from scipy.stats import norm


class CalcRequest(BaseModel):
    # Reject unknown fields so a stale client sending a renamed field (e.g. the old
    # demand_std_lt) fails with 422 instead of silently computing with a 0 default.
    model_config = ConfigDict(extra="forbid")

    action: str = Field(description="calc_cv | calc_eoq | calc_safety_stock | calc_rop | calc_stockout_cost")
    demand_list: list[float] = []
    annual_demand: float = 0
    order_cost: float = 0
    hold_cost_per_unit: float = 0
    lt: float = 0
    service_level: float = 0.95
    demand_std_daily: float = 0   # 改名：demand_std_lt -> demand_std_daily
    avg_demand_per_day: float = 0
    stockout_qty: float = 0
    unit_gross_margin: float = 0
    extra_cost: float = 0


def calc_cv(demand_list):
    if not demand_list:
        return {"err": "demand_list 不能为空"}
    arr = np.array(demand_list, dtype=float)
    mean_d = float(np.mean(arr))
    std_d = float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0
    if mean_d == 0:
        return {"mean": 0.0, "std": std_d, "cv": None, "risk_tag": "no_demand"}
    cv = std_d / mean_d
    return {"mean": round(mean_d, 4), "std": round(std_d, 4),
            "cv": round(cv, 4), "risk_tag": "high_cv" if cv > 0.5 else "normal"}


def calc_eoq(d, s, h):
    if h <= 0:
        return {"err": "单位持有成本必须大于 0"}
    if d <= 0 or s <= 0:
        return {"err": "年需求与单次订货成本必须大于 0"}
    return {"eoq": round(float(np.sqrt(2 * d * s / h)), 2)}


def calc_safety_stock(lt, service_level, demand_std_daily):
    if lt <= 0:
        return {"err": "提前期必须大于 0"}
    if not 0.5 <= service_level < 1:
        return {"err": "服务水平需在 0.5 到 1 之间"}
    z = float(norm.ppf(service_level))
    ss = z * demand_std_daily * float(np.sqrt(lt))
    return {"z": round(z, 4), "safety_stock": round(ss, 2)}


def calc_rop(avg_daily, lt, ss):
    return {"rop": round(avg_daily * lt + ss, 2)}


def calc_stockout_cost(qty, margin, extra=0):
    return {"stockout_cost": round(qty * margin + extra, 2)}


def dispatch_calc(req: CalcRequest):
    if req.action == "calc_cv":
        return calc_cv(req.demand_list)
    if req.action == "calc_eoq":
        return calc_eoq(req.annual_demand, req.order_cost, req.hold_cost_per_unit)
    if req.action == "calc_safety_stock":
        return calc_safety_stock(req.lt, req.service_level, req.demand_std_daily)
    if req.action == "calc_rop":
        ss = calc_safety_stock(req.lt, req.service_level, req.demand_std_daily)
        if "err" in ss:
            return ss
        return calc_rop(req.avg_demand_per_day, req.lt, ss["safety_stock"])
    if req.action == "calc_stockout_cost":
        return calc_stockout_cost(req.stockout_qty, req.unit_gross_margin, req.extra_cost)
    return {"err": "unknown action: " + req.action}
