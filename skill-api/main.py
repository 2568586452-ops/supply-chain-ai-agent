# skill-api/main.py — 计算与仿真服务 + 第七步大屏联动 + 第八步人工干预回流
import asyncio
import os

import uvicorn
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from db import fetch_all
from intent import route_intent
from manual import list_active_constraints, submit_intervention
from push import SCHEMA_VERSION, alert_event, build_snapshot, manager
from round_engine import run_round
from skill_calc import CalcRequest, dispatch_calc
from skill_sim import SimRequest, inventory_monte_carlo
import simulator

app = FastAPI(title="Inventory Skill API")
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)


@app.on_event("startup")
async def _bind_loop():
    # 供后台批处理线程 threadsafe 广播到 WS
    manager.bind_loop(asyncio.get_running_loop())
    # 动态数据源模拟器：需求流水持续流入 → 定时跑批 → 实时推送（SIM_AUTO=0 关闭）
    if os.getenv("SIM_AUTO", "1") != "0":
        app.state.sim_task = asyncio.create_task(simulator.sim_loop())


@app.get("/api/sim_status")
def api_sim_status():
    """动态模拟器状态：是否运行 / 周期 / 已跑轮次 / 最近业务事件。"""
    return simulator.state()


class SimControl(BaseModel):
    action: str                 # start / stop
    interval: float | None = None


@app.post("/api/sim_control")
async def api_sim_control(body: SimControl):
    if body.action == "start":
        st = simulator.set_running(True, body.interval)
    elif body.action == "stop":
        st = simulator.set_running(False)
    else:
        raise HTTPException(400, "action 仅支持 start/stop")
    return st


@app.get("/health")
def health():
    return {"status": "ok", "schema_version": SCHEMA_VERSION}


@app.post("/skill/supply_chain_inventory_calc")
def api_calc(req: CalcRequest):
    return dispatch_calc(req)


@app.post("/skill/inventory-simulation-skill")
def api_sim(req: SimRequest):
    return inventory_monte_carlo(req)


# ---------------- 第七步：实时大屏联动 ----------------

@app.get("/api/snapshot")
def api_snapshot():
    """首屏加载：HTTP 拉全量快照，不依赖 WebSocket（表16 第 1 行）。"""
    return build_snapshot()


@app.websocket("/ws/dashboard")
async def ws_dashboard(ws: WebSocket):
    """大屏 WS 通道：连接建立即推一次全量快照，之后接收聚合增量推送。"""
    await manager.connect(ws)
    try:
        await ws.send_json(await run_in_threadpool(build_snapshot))
        while True:
            # 大屏是只读端：仅心跳/忽略入站消息，避免误当作控制通道
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(ws)


@app.post("/api/run_round")
async def api_run_round(body: dict | None = None):
    """触发一轮批处理（生产环境由 DSH cron 触发编排；联调用此入口）。

    执行完后聚合推送一次 dashboard_update（S6-01：绝不逐 SKU 推送）。
    """
    batch_id = (body or {}).get("batch_id")
    payload = await run_in_threadpool(run_round, batch_id)
    clients = await manager.broadcast(payload)
    if payload.get("expired_locks"):
        await manager.broadcast(alert_event(
            "lock_expired",
            f"锁定到期自动解除：{','.join(payload['expired_locks'])}",
            {"sku_ids": payload["expired_locks"], "batch_id": payload["batch_id"]}))
    if not payload.get("sim_pass_all"):
        await manager.broadcast(alert_event(
            "sim_fail", "本轮存在仿真校验未通过的 SKU，已转人工告警",
            {"batch_id": payload["batch_id"]}))
    return {"batch_id": payload["batch_id"], "summary": payload["summary"],
            "pushed_to_clients": clients}


# ---------------- 第八步：人工干预回流 ----------------

class ManualInterveneBody(BaseModel):
    sku_id: str
    action: str            # lock / unlock / override_param / open_capacity
    param_key: str | None = None
    param_value: float | None = None
    expire_at: str | None = None
    version: int | None = None   # 乐观锁版本（unlock 时必带）
    operator: str = "anonymous"
    reason: str = ""


@app.post("/api/manual_intervene")
async def api_manual_intervene(body: ManualInterveneBody):
    """大屏人工干预入口（manual_reflow Agent 的机器执行层）。"""
    result = await run_in_threadpool(submit_intervention, body.model_dump())
    if result["valid"]:
        # 干预即时可见：推送锁定清单变化 + 强提醒（表16 第 3 行）
        locks = await run_in_threadpool(
            lambda: [r["sku_id"] for r in list_active_constraints()["locks"]])
        await manager.broadcast({
            "type": "manual_update", "batch_id": "",
            "summary": {}, "manual_lock_sku": locks,
        })
        await manager.broadcast(alert_event(
            body.action, result["operate_log"], result["change_content"] or {}))
    return JSONResponse(result, status_code=200 if result["valid"] else 409)


@app.get("/api/manual_constraints")
def api_manual_constraints():
    """生效中的约束清单（含乐观锁 version，供大屏解锁时回传）。"""
    return list_active_constraints()


@app.get("/api/operation_log")
def api_operation_log(limit: int = 50):
    """操作追溯：前后值与操作人（卡点 S7-04）。"""
    return {"items": fetch_all(
        "SELECT id, batch_id, agent, action, before_val, after_val, created_at"
        " FROM operation_log ORDER BY id DESC LIMIT %s", (min(limit, 200),))}


@app.post("/api/agent_task")
async def api_agent_task(body: dict):
    """用户意图与业务问题入口（scheduler 调度 Agent 的机器执行层）。

    路由分支：constraint→人工回流 / run_round→触发编排 / diagnose→台账诊断 /
    report→台账概览 / 闲聊拒绝 / 模糊澄清。调度层不做任何库存计算。
    """
    text = (body.get("question") or body.get("text") or "").strip()
    operator = (body.get("operator") or "anonymous").strip()
    if not text:
        return JSONResponse({"next_node": "clarify", "context_payload": {
            "clarify": "请输入指令或业务问题"},
            "flow_log": "scheduler: 空输入", "fuse_flag": False, "answer": None})

    routed = await run_in_threadpool(route_intent, text, operator)

    if routed["next_node"] == "run_round":
        payload = await run_in_threadpool(run_round, None)
        clients = await manager.broadcast(payload)
        routed["context_payload"] = {"batch_id": payload["batch_id"],
                                     "summary": payload["summary"],
                                     "summary_text": payload["summary_text"]}
        routed["answer"] = {"text": payload["summary_text"],
                            "sources": ["round_engine → 台账"]}
        routed["pushed_to_clients"] = clients
    elif routed["next_node"] == "manual_reflow" and routed["context_payload"].get("valid"):
        locks = await run_in_threadpool(
            lambda: [r["sku_id"] for r in list_active_constraints()["locks"]])
        await manager.broadcast({"type": "manual_update", "batch_id": "",
                                 "summary": {}, "manual_lock_sku": locks})
        await manager.broadcast(alert_event(
            "intent_constraint", routed["context_payload"].get("operate_log") or "",
            routed["context_payload"].get("change_content") or {}))

    return JSONResponse(routed)


# 大屏静态页：http://127.0.0.1:8000/dashboard/index.html
_dboard = os.path.join(os.path.dirname(__file__), "..", "dashboard")
app.mount("/dashboard", StaticFiles(directory=_dboard, html=True), name="dashboard")


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=False)
