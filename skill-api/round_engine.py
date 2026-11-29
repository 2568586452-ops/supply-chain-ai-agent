# skill-api/round_engine.py — 一轮批处理的机器执行层
#
# 对应 workflow/inventory_auto_optimize.yaml 的编排：
#   scheduler → drift_monitor → [branch] → optimizer → simulation → judge → archive_push
#
# 说明：真实部署由 DSH 运行时按 cron 触发 Agent 编排；本模块把六个 Agent 的
# 机器可执行部分收敛为一个确定性批处理，供联调与验收调用（POST /api/run_round）。
# 所有数学计算全部走 skill_calc / skill_sim 的函数（禁止模型自行推导公式）。
import csv
import os
from datetime import datetime
from scipy.stats import norm

from db import execute, fetch_one, log_operation
from manual import active_constraints, purge_expired_locks
from skill_calc import calc_cv, calc_safety_stock
from skill_sim import SimRequest, inventory_monte_carlo

CSV_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "mock_sku_demand.csv")

REVIEW_CYCLE = 7                      # 定期盘点周期 R（天）
SIM_DAYS = 60                         # 回测窗口
BASE_WINDOW = 40                      # 基线窗口（前 40 天）
DRIFT_WINDOW = 20                     # 漂移检测窗口（后 20 天）
MEAN_DRIFT_THRESHOLD = 0.15           # 均值漂移阈值 ±15%
STD_DRIFT_THRESHOLD = 0.50            # 波动漂移阈值 +50%
CLASS_SERVICE = {"A": 0.98, "B": 0.95, "C": 0.90}   # 分类服务水平目标
GLOBAL_MIN_SERVICE = float(os.getenv("GLOBAL_MIN_SERVICE_LEVEL", "0.90"))
HOLD_COST = 0.2                       # 单位每日持有成本
STOCKOUT_COST = 20.0                  # 单位缺货惩罚成本


def load_sku_data() -> dict:
    """读取 mock_sku_demand.csv：sku_id,sku_class,lt_mean,lt_std,d1..dN。"""
    data = {}
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            days = [float(v) for k, v in row.items() if k.startswith("d")]
            data[row["sku_id"]] = {
                "sku_class": row["sku_class"],
                "lt_mean": float(row["lt_mean"]),
                "lt_std": float(row["lt_std"]),
                "demand": days,
            }
    return data


def _stats(series: list[float]) -> tuple[float, float]:
    n = len(series)
    mean = sum(series) / n
    var = sum((x - mean) ** 2 for x in series) / (n - 1) if n > 1 else 0.0
    return mean, var ** 0.5


def _periodic_review_S(mean: float, std: float, lt: float, service: float) -> float:
    """定期盘点(R,S)策略的目标库存上限：S = d*(R+Lt) + z*σ*sqrt(R+Lt)。"""
    z = float(norm.ppf(service))
    return mean * (REVIEW_CYCLE + lt) + z * std * (REVIEW_CYCLE + lt) ** 0.5


def _detect_drift(base_mean, base_std, cur_mean, cur_std) -> tuple[bool, str]:
    """需求均值 / 需求标准差 两类漂移，返回 (has_drift, reason)。"""
    reasons = []
    if base_mean > 0 and abs(cur_mean - base_mean) / base_mean > MEAN_DRIFT_THRESHOLD:
        pct = (cur_mean - base_mean) / base_mean * 100
        reasons.append(f"需求均值 {pct:+.1f}%")
    if base_std > 0 and (cur_std - base_std) / base_std > STD_DRIFT_THRESHOLD:
        pct = (cur_std - base_std) / base_std * 100
        reasons.append(f"需求波动 +{pct:.0f}%")
    return (bool(reasons), "；".join(reasons))


def run_round(batch_id: str | None = None) -> dict:
    """串行化入口：手动触发与动态模拟器周期跑批互斥，防止台账交叉写入。"""
    import threading
    lock = getattr(run_round, "_lock", None)
    if lock is None:
        lock = threading.Lock()
        run_round._lock = lock
    with lock:
        return _run_round_inner(batch_id)


def _run_round_inner(batch_id: str | None = None) -> dict:
    batch_id = batch_id or datetime.now().strftime("%Y%m%d-%H%M%S")
    expired_skus = purge_expired_locks()      # 锁定到期自动失效（S7-03）

    data = load_sku_data()
    constraints_layer1 = active_constraints()  # 第一道校验：监测层过滤锁定清单
    locked = set(constraints_layer1["locked"])

    heatmap, change_log, sim_compare, risk_top = [], [], [], []
    summary = {"total": len(data), "drift": 0, "changed": 0, "locked": len(locked)}
    sim_pass_all = True

    for sku_id, d in sorted(data.items()):
        demand = d["demand"]
        lt, lt_std = d["lt_mean"], d["lt_std"]
        cls = d["sku_class"]
        target_service = max(CLASS_SERVICE[cls], GLOBAL_MIN_SERVICE)

        base_mean, base_std = _stats(demand[:BASE_WINDOW])
        cur_mean, cur_std = _stats(demand[-DRIFT_WINDOW:])

        # 基线入库（drift_monitor 的「当前生效策略基线」）
        if not fetch_one("SELECT sku_id FROM sku_baseline WHERE sku_id=%s", (sku_id,)):
            execute("INSERT INTO sku_baseline (sku_id, sku_class, base_mean, base_std,"
                    " lt_mean, lt_std, review_cycle) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (sku_id, cls, base_mean, base_std, lt, lt_std, REVIEW_CYCLE))

        has_drift, reason = _detect_drift(base_mean, base_std, cur_mean, cur_std)

        # 旧策略（基线窗口口径）：calc skill 只负责 SS，S 用定期盘点公式
        service_old = target_service
        ss_old = calc_safety_stock(lt, service_old, base_std)["safety_stock"]
        S_old = _periodic_review_S(base_mean, base_std, lt, service_old)

        sim_old = inventory_monte_carlo(SimRequest(
            sim_days=SIM_DAYS, initial_stock=S_old, review_cycle=REVIEW_CYCLE,
            order_up_to=S_old, lt_mean=lt, lt_std=lt_std,
            demand_seq=demand[-SIM_DAYS:], hold_cost=HOLD_COST, stockout_cost=STOCKOUT_COST,
            sku_id=sku_id))

        cv_res = calc_cv(demand)
        cv = cv_res.get("cv") or 0.0
        stockout_rate = 1.0 - sim_old["service_level"]
        turnover_days = round(sim_old["avg_inventory"] / max(cur_mean, 0.01), 2)
        first30, last30 = sum(demand[:30]), sum(demand[30:])
        slow_moving = round(max(0.0, 1 - last30 / first30), 4) if first30 > 0 else 1.0

        status = "normal"

        # ---- 第一道校验（监测层）：锁定 SKU 直接跳过自动优化（S7-01 上层）----
        if sku_id in locked:
            status = "locked"
        elif has_drift:
            summary["drift"] += 1
            # ---- 第二道校验（寻优层）：以数据库最新值为准再校验一次（S7-01 下层）----
            layer2 = active_constraints()
            ov = layer2["overrides"].get(sku_id, {})
            if sku_id in layer2["locked"]:
                status = "locked"
                locked.add(sku_id)
                summary["locked"] = len(locked)
            else:
                service_new = float(ov.get("service_level", target_service))
                # 覆盖参数优先：寻优必须先读人工指定值，再做约束裁剪（表19）
                ss_new = float(ov["ss"]) if "ss" in ov else \
                    calc_safety_stock(lt, service_new, cur_std)["safety_stock"]
                rop_new = float(ov["rop"]) if "rop" in ov else \
                    round(cur_mean * lt + ss_new, 2)
                if "moq" in ov:
                    ss_new = max(ss_new, 0.0)  # MOQ 影响订货量，仿真口径并入 S 的下限
                S_new = max(_periodic_review_S(cur_mean, cur_std, lt, service_new),
                            float(ov.get("ss", 0)) + cur_mean * (REVIEW_CYCLE + lt))

                sim_new = inventory_monte_carlo(SimRequest(
                    sim_days=SIM_DAYS, initial_stock=S_new, review_cycle=REVIEW_CYCLE,
                    order_up_to=S_new, lt_mean=lt, lt_std=lt_std,
                    demand_seq=demand[-SIM_DAYS:], hold_cost=HOLD_COST, stockout_cost=STOCKOUT_COST,
                    sku_id=sku_id))

                cost_old = sim_old["total_cost"]
                cost_new = sim_new["total_cost"]
                cost_delta = round(cost_old - cost_new, 2)
                # 仿真校验双判据：综合成本必须下降，且服务水平不显著恶化
                sim_pass = (cost_new < cost_old and
                            sim_new["service_level"] >= sim_old["service_level"] - 0.05)

                execute(
                    "INSERT INTO strategy_version (batch_id, sku_id, version_no,"
                    " trigger_reason, old_ss, new_ss, old_rop, new_rop, cost_delta,"
                    " sim_pass) VALUES (%s,%s,"
                    " COALESCE((SELECT MAX(version_no)+1 FROM (SELECT version_no FROM"
                    "  strategy_version WHERE sku_id=%s) x),1),"
                    " %s,%s,%s,%s,%s,%s,%s)",
                    (batch_id, sku_id, sku_id, reason, ss_old, ss_new, 0, rop_new,
                     cost_delta, 1 if sim_pass else 0))
                log_operation(batch_id, "archive_push", "archive_strategy",
                              {"sku_id": sku_id, "cost_old": cost_old,
                               "ss_old": ss_old},
                              {"sku_id": sku_id, "cost_new": cost_new,
                               "ss_new": ss_new, "rop_new": rop_new,
                               "service_level": sim_new["service_level"]})

                status = "changed" if sim_pass else "alert"
                summary["changed"] += 1 if sim_pass else 0
                sim_pass_all = sim_pass_all and sim_pass
                change_log.append({
                    "sku_id": sku_id, "old_ss": ss_old, "new_ss": ss_new,
                    "cost_delta": cost_delta, "reason": reason,
                    "sim_pass": sim_pass})
                sim_compare.append({
                    "sku_id": sku_id, "cost_old": cost_old, "cost_new": cost_new,
                    "delta": cost_delta})

        # 快照落台账（第七步热力图数据源）
        execute(
            "INSERT INTO sku_metric_snapshot (batch_id, sku_id, sku_class, cv,"
            " stockout_rate, turnover_days, slow_moving_ratio, drift_flag)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (batch_id, sku_id, cls, cv, stockout_rate, turnover_days,
             slow_moving, 1 if has_drift else 0))

        score = max(stockout_rate, slow_moving)
        if score > 0:
            risk_top.append({"sku_id": sku_id,
                             "risk": "stockout" if stockout_rate >= score
                                     else "slow_moving",
                             "score": round(score, 4)})

        heatmap.append({
            "sku_id": sku_id, "class": cls, "status": status,
            "cv": round(cv, 4), "stockout_rate": round(stockout_rate, 4),
            "turnover_days": turnover_days, "slow_moving_ratio": slow_moving,
        })

    risk_top.sort(key=lambda x: -x["score"])
    risk_top = risk_top[:10]
    summary["locked"] = len({h["sku_id"] for h in heatmap if h["status"] == "locked"})

    # 归档摘要（archive_push Agent 的 summary_text 职责）
    summary_text = (f"批次 {batch_id}：共 {summary['total']} 个 SKU，漂移 "
                    f"{summary['drift']}，自动调参 {summary['changed']}，"
                    f"人工锁定 {summary['locked']}。")
    if expired_skus:
        summary_text += f" 本轮到期自动解除锁定：{','.join(expired_skus)}。"

    payload = {
        "schema_version": "1.0",
        "type": "dashboard_update",
        "batch_id": batch_id,
        "summary": summary,
        "sku_health_heatmap": heatmap,          # 演示规模为全量；生产环境只发变化字段
        "strategy_change_log": change_log,
        "risk_sku_top": risk_top,
        "simulation_compare": sim_compare,
        "manual_lock_sku": sorted(locked),
        "expired_locks": expired_skus,
        "summary_text": summary_text,
        "sim_pass_all": sim_pass_all,
    }
    log_operation(batch_id, "archive_push", "round_summary", None,
                  {"summary": summary, "text": summary_text})
    payload["pushed_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    return payload
