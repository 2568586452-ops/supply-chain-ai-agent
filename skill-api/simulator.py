# skill-api/simulator.py — 动态数据源模拟器（演示用）
#
# 模拟真实业务里「ERP 需求流水持续流入 → 数据库动态变化 → 下一轮跑批拾取 →
# 台账更新 → WebSocket 推送大屏」的完整闭环，替代生产环境由 DSH cron
# （0 2,6,10,14,18,22 * * *）触发的定时编排。演示时把轮次压缩到秒级。
#
# 机制：
#   1. 每个周期向 mock_sku_demand.csv 追加 1~3 个 SKU 的新一天需求
#      （正常日按该 SKU 当前需求机制采样；小概率发生机制切换=漂移事件）
#   2. 随后触发一轮 run_round（等价 cron 到点），监测层/寻优层/仿真层/
#      台账层全部真实执行
#   3. run_round 返回的聚合 payload 由 main.py 广播给所有在线大屏
#
# 数据口径与 round_engine 完全一致：基线窗口 demand[:40] 固定不变，
# 漂移窗口 demand[-20:] 随追加滑动 —— 只追加不截断，保证基线稳定。
import asyncio
import csv
import os
import random
import threading

CSV_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "mock_sku_demand.csv")

MUTATE_MIN, MUTATE_MAX = 1, 3          # 每周期追加需求的 SKU 数
DRIFT_PROB = 0.18                      # 单 SKU 发生机制切换（漂移事件）的概率
MEAN_SHIFT = (0.55, 1.6)              # 漂移时均值缩放区间
STD_SHIFT = (1.2, 2.6)                # 漂移时波动放大区间

_lock = threading.Lock()
_state = {
    "running": False,
    "interval": max(3.0, float(os.getenv("SIM_INTERVAL", "10"))),
    "cycles": 0,
    "last_batch": None,
    "last_events": [],
    "regimes": {},                      # sku_id -> {"mean": m, "std": s}
}


def state() -> dict:
    return dict(_state)


def _load_rows() -> tuple[list[str], list[dict]]:
    """读取需求数据；文件缺失/为空/损坏时自动重建 12 SKU×60 天基线。"""
    if not os.path.exists(CSV_PATH) or os.path.getsize(CSV_PATH) < 50:
        return _rebuild_seed()
    try:
        with open(CSV_PATH, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            fieldnames = list(reader.fieldnames or [])
            rows = list(reader)
        if not fieldnames or not rows or not all(
                k in fieldnames for k in ("sku_id", "sku_class", "lt_mean", "lt_std")):
            return _rebuild_seed()
        return fieldnames, rows
    except Exception:
        return _rebuild_seed()


def _rebuild_seed() -> tuple[list[str], list[dict]]:
    """重建演示基线数据（与原始 mock 同参数，含预置漂移/呆滞特征）。"""
    random.seed(2026)
    n_days = 60
    fieldnames = ["sku_id", "sku_class", "lt_mean", "lt_std"] + \
                 [f"d{i+1}" for i in range(n_days)]
    spec = [
        ("SKU-001", "A", 5, 1, 50, 10, 50, 10),
        ("SKU-002", "A", 4, 1, 80, 30, 80, 30),
        ("SKU-003", "A", 5, 2, 40, 8, 60, 10),
        ("SKU-004", "B", 6, 2, 20, 5, 20, 14),
        ("SKU-005", "B", 4, 1, 30, 8, 30, 8),
        ("SKU-006", "C", 3, 1, 5, 2, 2, 1),
        ("SKU-007", "B", 5, 1, 15, 4, 15, 4),
        ("SKU-008", "A", 6, 2, 100, 20, 130, 22),
        ("SKU-009", "C", 3, 1, 2, 1, 1, 0.5),
        ("SKU-010", "B", 4, 1, 25, 12, 25, 12),
        ("SKU-011", "A", 5, 1, 60, 8, 60, 8),
        ("SKU-012", "C", 3, 1, 3, 2, 3, 2),
    ]
    rows = []
    for sid, cls, lt, lts, bm, bs, cm, csd in spec:
        row = {"sku_id": sid, "sku_class": cls, "lt_mean": str(lt), "lt_std": str(lts)}
        for i in range(n_days):
            m, s = (bm, bs) if i < n_days - 20 else (cm, csd)
            row[f"d{i+1}"] = str(round(max(0.0, random.gauss(m, s)), 1))
        rows.append(row)
    random.seed()
    _state["regimes"] = {}          # 基线重建后需求机制从头演化
    _save_rows(fieldnames, rows)
    return fieldnames, rows


def _save_rows(fieldnames: list[str], rows: list[dict]) -> None:
    """原子写回：先写临时文件再 os.replace，进程被硬杀也不会损坏数据源。"""
    tmp_path = CSV_PATH + ".tmp"
    with open(tmp_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp_path, CSV_PATH)


def _regime_of(sku_id: str, days: list[float]) -> dict:
    """当前需求机制：首轮用最近 20 天统计，之后沿用内存状态（跨周期连续演化）。"""
    reg = _state["regimes"].get(sku_id)
    if reg is None:
        tail = days[-20:] or [1.0]
        mean = sum(tail) / len(tail)
        var = sum((x - mean) ** 2 for x in tail) / max(1, len(tail) - 1)
        reg = {"mean": max(mean, 0.5), "std": max(var ** 0.5, 0.3)}
        _state["regimes"][sku_id] = reg
    return reg


def _sanitize(rows: list[dict]) -> None:
    """历史空缺需求值回填（用该 SKU 已有需求的均值±20% 采样），保证 CSV 稠密。"""
    for row in rows:
        for k, v in list(row.items()):
            if k and k.startswith("d") and not v:
                vals = [float(x) for kk, x in row.items()
                        if kk and kk.startswith("d") and x]
                m = sum(vals) / len(vals) if vals else 1.0
                row[k] = str(round(max(0.0, random.gauss(m, max(0.3, m * 0.2))), 1))


def mutate_demand() -> list[dict]:
    """所有 SKU 追加新一天需求流水（真实 ERP 口径），抽中的 SKU 叠加漂移事件。"""
    with _lock:
        fieldnames, rows = _load_rows()
        _sanitize(rows)
        events = []
        n_pick = random.randint(MUTATE_MIN, MUTATE_MAX)
        picked_ids = {r["sku_id"] for r in random.sample(rows, min(n_pick, len(rows)))}
        day_key = f"d{len([k for k in fieldnames if k.startswith('d')]) + 1}"
        if day_key not in fieldnames:
            fieldnames.append(day_key)

        for row in rows:
            sku_id = row["sku_id"]
            days = [float(v) for k, v in row.items() if k and k.startswith("d") and v]
            # 基线窗口（前 40 天，固定不滑动）——漂移幅度的天然参照与天花板
            base = days[:40] or days or [1.0]
            base_mean = sum(base) / len(base)
            base_var = sum((x - base_mean) ** 2 for x in base) / max(1, len(base) - 1)
            base_std = max(base_var ** 0.5, 0.3)
            reg = _regime_of(sku_id, days)
            event = None
            if sku_id in picked_ids and random.random() < DRIFT_PROB:
                kind = random.choice(["mean", "std"])
                if kind == "mean":
                    factor = random.uniform(*MEAN_SHIFT) * random.choice([1, -1])
                    reg["mean"] = max(0.3, reg["mean"] * (1 + factor)
                                      if abs(factor) < 1 else reg["mean"] * factor)
                    event = f"{sku_id} 需求均值突变 {factor:+.0%}"
                else:
                    reg["std"] = max(0.3, reg["std"] * random.uniform(*STD_SHIFT))
                    event = f"{sku_id} 需求波动放大（σ→{reg['std']:.1f}）"
                # 上界封顶：均值 ≤ 基线均值 3 倍，σ ≤ 基线 σ 4 倍且 ≤ 均值 1.5 倍（CV≤1.5），
                # 防止乘法漂移长期复利后需求失真（演示跑一整天也不会出现天文数字）
                reg["mean"] = max(0.3, min(reg["mean"], base_mean * 3))
                reg["std"] = max(0.3, min(reg["std"], base_std * 4, reg["mean"] * 1.5))
            val = max(0.0, random.gauss(reg["mean"], reg["std"]))
            row[day_key] = str(round(val, 1))
            events.append({"sku_id": sku_id, "event": event
                           or f"{sku_id} 新增需求流水 {round(val, 1)}",
                           "drift": event is not None, "value": round(val, 1)})
        _save_rows(fieldnames, rows)
        _state["last_events"] = events
        return events


def set_running(running: bool, interval: float | None = None) -> dict:
    _state["running"] = running
    if interval and interval >= 3:
        _state["interval"] = float(interval)
    return state()


async def sim_loop() -> None:
    """后台任务：周期性 需求流入 → 跑批 → 广播。由 main.py startup 启动。"""
    # 懒导入避免循环依赖
    from main import manager
    from push import alert_event
    from round_engine import run_round

    from fastapi.concurrency import run_in_threadpool

    _state["running"] = True
    while True:
        interval = _state["interval"]
        if not _state["running"]:
            await asyncio.sleep(1)
            continue
        await asyncio.sleep(interval)
        try:
            events = await run_in_threadpool(mutate_demand)
            payload = await run_in_threadpool(run_round, None)
            _state["cycles"] += 1
            _state["last_batch"] = payload.get("batch_id")
            await manager.broadcast(payload)
            for ev in events:
                if ev.get("drift"):
                    await manager.broadcast(alert_event(
                        "demand_shift", ev["event"],
                        {"sku_id": ev["sku_id"], "value": ev["value"]}))
        except Exception as e:  # 模拟器异常不拖垮服务
            _state["last_events"] = [{"sku_id": "-", "event": f"模拟器异常：{e}",
                                      "drift": False, "value": 0}]
            await asyncio.sleep(3)
