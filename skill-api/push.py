# skill-api/push.py — 第七步：实时大屏联动
#
# 教程第 9 章落地要点：
# 1. payload schema 1.0，双方只认结构不认文字，字段调整必须同步升版本号（S6-05）；
# 2. 聚合推送：按批次汇总一次，只推变化字段，禁止逐 SKU 推送（S6-01）；
# 3. 首屏加载 HTTP 拉全量快照；WS 连接建立/断线重连后也先推一次全量（S6-02）；
# 4. 时间统一 ISO8601 字符串，前端按本地时区格式化（S6-05）；
# 5. 大屏只读快照与台账，计算由 Agent 异步完成（S6-03）。
import asyncio
from datetime import datetime

from fastapi import WebSocket

from db import fetch_all, fetch_one
from manual import active_locks, purge_expired_locks

SCHEMA_VERSION = "1.0"


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _latest_batch() -> str | None:
    row = fetch_one(
        "SELECT batch_id FROM sku_metric_snapshot ORDER BY id DESC LIMIT 1")
    return row["batch_id"] if row else None


def build_snapshot() -> dict:
    """全量快照（HTTP /api/snapshot 与 WS 首连共用）。"""
    purge_expired_locks()
    batch_id = _latest_batch()
    locks = active_locks()
    locked_ids = [r["sku_id"] for r in locks]

    heatmap: list[dict] = []
    summary = {"total": 0, "drift": 0, "changed": 0, "locked": len(locked_ids)}
    risk_top: list[dict] = []
    change_log: list[dict] = []
    sim_compare: list[dict] = []

    if batch_id:
        rows = fetch_all(
            "SELECT m.* FROM sku_metric_snapshot m"
            " JOIN (SELECT sku_id, MAX(id) AS mid FROM sku_metric_snapshot"
            "       WHERE batch_id=%s GROUP BY sku_id) t"
            "   ON m.id = t.mid WHERE m.batch_id=%s ORDER BY m.sku_id",
            (batch_id, batch_id))
        summary["total"] = len(rows)
        summary["drift"] = sum(1 for r in rows if r["drift_flag"])
        # 仿真判定：本轮 sim_pass=0 的漂移 SKU 在热力图上标红（告警分支）
        fail_skus = {r["sku_id"] for r in fetch_all(
            "SELECT DISTINCT sku_id FROM strategy_version"
            " WHERE batch_id=%s AND sim_pass=0", (batch_id,))}
        for r in rows:
            if r["sku_id"] in locked_ids:
                status = "locked"
            elif r["sku_id"] in fail_skus:
                status = "alert"
            elif r["drift_flag"]:
                status = "changed"
            else:
                status = "normal"
            heatmap.append({
                "sku_id": r["sku_id"],
                "class": r["sku_class"] or "C",
                "status": status,
                "cv": float(r["cv"] or 0),
                "stockout_rate": float(r["stockout_rate"] or 0),
                "turnover_days": float(r["turnover_days"] or 0),
                "slow_moving_ratio": float(r["slow_moving_ratio"] or 0),
            })
            score = max(float(r["stockout_rate"] or 0),
                        float(r["slow_moving_ratio"] or 0))
            if score > 0:
                risk_top.append({
                    "sku_id": r["sku_id"],
                    "risk": "stockout" if float(r["stockout_rate"] or 0) >= score
                            else "slow_moving",
                    "score": round(score, 4),
                })
        risk_top.sort(key=lambda x: -x["score"])
        risk_top = risk_top[:10]

        sv = fetch_all(
            "SELECT s.* FROM strategy_version s"
            " JOIN (SELECT sku_id, MAX(id) AS mid FROM strategy_version"
            "       WHERE batch_id=%s GROUP BY sku_id) t"
            "   ON s.id = t.mid WHERE s.batch_id=%s ORDER BY s.sku_id",
            (batch_id, batch_id))
        summary["changed"] = len(sv)
        for r in sv:
            change_log.append({
                "sku_id": r["sku_id"],
                "old_ss": float(r["old_ss"] or 0),
                "new_ss": float(r["new_ss"] or 0),
                "cost_delta": float(r["cost_delta"] or 0),
                "reason": r["trigger_reason"] or "",
                "sim_pass": bool(r["sim_pass"]),
            })
        sim_compare = _build_sim_compare(batch_id)

    return {
        "schema_version": SCHEMA_VERSION,
        "type": "snapshot",
        "batch_id": batch_id or "",
        "pushed_at": _now_iso(),
        "summary": summary,
        "sku_health_heatmap": heatmap,
        "strategy_change_log": change_log,
        "risk_sku_top": risk_top,
        "simulation_compare": sim_compare,
        "manual_lock_sku": locked_ids,
    }


def _build_sim_compare(batch_id: str) -> list[dict]:
    """simulation_compare：新旧策略成本对比，来源为 operation_log 中 archive 记录。"""
    import ast

    def _parse(s):
        """兼容两种历史格式：JSON（新）与 str(dict)（旧，单引号）。"""
        if not s:
            return {}
        try:
            return json_loads(s)
        except Exception:
            try:
                return ast.literal_eval(s)
            except Exception:
                return {}

    rows = fetch_all(
        "SELECT before_val, after_val FROM operation_log"
        " WHERE action='archive_strategy' AND batch_id=%s ORDER BY id", (batch_id,))
    out = []
    for r in rows:
        before = _parse(r["before_val"])
        after = _parse(r["after_val"])
        if not after.get("sku_id"):
            continue
        out.append({
            "sku_id": after.get("sku_id", ""),
            "cost_old": before.get("cost_old"),
            "cost_new": after.get("cost_new"),
            "delta": round((before.get("cost_old") or 0) - (after.get("cost_new") or 0), 2),
        })
    return out


def json_loads(s):
    import json as _json
    return _json.loads(s) if s else {}


class DashboardPushManager:
    """WebSocket 连接管理：聚合广播，不逐 SKU 推送（S6-01）。"""

    def __init__(self):
        self._connections: list[WebSocket] = []
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """在 FastAPI 事件循环线程里绑定 loop，供后台批处理线程广播。"""
        self._loop = loop

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._connections.append(ws)

    def disconnect(self, ws: WebSocket) -> None:
        if ws in self._connections:
            self._connections.remove(ws)

    def broadcast_threadsafe(self, payload: dict) -> int:
        """供任意线程调用：把聚合 payload 推给所有在线大屏。"""
        if not self._connections or self._loop is None:
            return 0
        msg = _enrich(payload)
        n = 0
        for ws in list(self._connections):
            try:
                asyncio.run_coroutine_threadsafe(ws.send_json(msg), self._loop)
                n += 1
            except Exception:
                self.disconnect(ws)
        return n

    async def broadcast(self, payload: dict) -> int:
        msg = _enrich(payload)
        n = 0
        for ws in list(self._connections):
            try:
                await ws.send_json(msg)
                n += 1
            except Exception:
                self.disconnect(ws)
        return n


def _enrich(payload: dict) -> dict:
    """统一补 schema_version / pushed_at（S6-04：前端按 schema_version 做兼容分支）。"""
    out = dict(payload)
    out.setdefault("schema_version", SCHEMA_VERSION)
    out.setdefault("pushed_at", _now_iso())
    return out


manager = DashboardPushManager()


def alert_event(alert_type: str, message: str, detail: dict | None = None) -> dict:
    """实时告警：熔断、锁定冲突、锁定到期自动解除等强提醒（表16 第 3 行）。"""
    return {"type": "alert", "alert_type": alert_type, "message": message,
            "detail": detail or {}}
