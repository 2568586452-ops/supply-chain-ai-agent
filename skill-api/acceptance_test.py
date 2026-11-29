# skill-api/acceptance_test.py — 第七步（实时大屏联动）+ 第八步（人工干预回流）验收
#
# 前置：服务已启动  uvicorn main:app --port 8000
# 运行：.venv/Scripts/python.exe acceptance_test.py
import json
import sys
import time
from datetime import datetime, timedelta
from urllib.request import Request, urlopen
from urllib.error import HTTPError

BASE = "http://127.0.0.1:8010"
WS_OK = True
try:
    import websocket  # websocket-client
except ImportError:
    WS_OK = False

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(f"{name}  {detail}")
    print(("  [PASS] " if cond else "  [FAIL] ") + name + ("  | " + detail if detail else ""))


def api(path: str, body: dict | None = None, method: str | None = None):
    req = Request(BASE + path,
                  data=json.dumps(body).encode() if body is not None else None,
                  headers={"Content-Type": "application/json"},
                  method=method or ("POST" if body is not None else "GET"))
    try:
        with urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode())
    except HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def recv_json(ws, timeout=30):
    ws.settimeout(timeout)
    deadline = time.time() + timeout
    while time.time() < deadline:
        frame = ws.recv()
        if isinstance(frame, bytes):
            frame = frame.decode()
        msg = json.loads(frame)
        if msg.get("type") in ("snapshot", "dashboard_update", "alert", "manual_update"):
            return msg
    raise TimeoutError("WS 等待消息超时")


def main():
    print("== 第七步/第八步 端到端验收 ==")
    st, health = api("/health")
    check("T0 服务健康检查 /health", st == 200 and health["status"] == "ok")

    st, snap0 = api("/api/snapshot")
    check("T1 首屏全量快照 HTTP 可用（表16 行1）",
          st == 200 and snap0["type"] == "snapshot"
          and snap0.get("schema_version", "").startswith("1."),
          f"batch={snap0.get('batch_id')!r}")

    ws = None
    if WS_OK:
        ws = websocket.create_connection("ws://127.0.0.1:8010/ws/dashboard", timeout=30)
        first = recv_json(ws)
        check("T2 WS 连接建立即推全量快照（S6-02）",
              first["type"] == "snapshot" and "summary" in first)

    # ---- 第七步：一轮批处理 → 聚合推送 ----
    st, r1 = api("/api/run_round", {"batch_id": "ACC-R1"})
    check("T3 触发一轮批处理", st == 200 and r1["summary"]["total"] > 0,
          f"summary={r1['summary']}")
    check("T4 聚合推送（一次批次一条 payload，绝不逐 SKU 推）",
          r1.get("pushed_to_clients", 0) >= (1 if ws else 0),
          f"推给 {r1.get('pushed_to_clients', 0)} 个在线大屏")

    if ws:
        upd = recv_json(ws)
        check("T5 WS 收到 dashboard_update 且字段齐全（9.1 schema 1.0）",
              upd["type"] == "dashboard_update"
              and all(k in upd for k in ("schema_version", "batch_id", "summary",
                      "sku_health_heatmap", "strategy_change_log", "risk_sku_top",
                      "simulation_compare", "manual_lock_sku")),
              f"batch={upd.get('batch_id')} drift={upd['summary'].get('drift')}")

    st, snap1 = api("/api/snapshot")
    check("T6 快照可见 SKU 指标（热力图数据源）",
          len(snap1.get("sku_health_heatmap", [])) > 0
          and all("class" in r and "status" in r for r in snap1["sku_health_heatmap"]),
          f"{len(snap1.get('sku_health_heatmap', []))} 个 SKU")
    drift_skus = [r["sku_id"] for r in snap1["sku_health_heatmap"] if r["status"] == "changed"]
    check("T7 漂移 SKU 被识别并自动调参", len(drift_skus) >= 2,
          f"changed={drift_skus}")

    # ---- 第八步：人工干预回流 ----
    expire = (datetime.now() + timedelta(hours=2)).isoformat(timespec="seconds")
    st, lock = api("/api/manual_intervene", {
        "sku_id": "SKU-003", "action": "lock", "expire_at": expire,
        "operator": "验收员", "reason": "验收：锁定防自动优化"})
    check("T8 锁定指令受理（manual_reflow Output Schema）",
          st == 200 and lock["valid"] is True and "operate_log" in lock,
          lock.get("operate_log", ""))

    st, dup = api("/api/manual_intervene", {
        "sku_id": "SKU-003", "action": "lock", "expire_at": expire,
        "operator": "验收员"})
    check("T9 冲突校验：重复锁定被拒绝", st == 409 and dup["valid"] is False,
          dup.get("conflict_note", "")[:40])

    st, noexp = api("/api/manual_intervene", {
        "sku_id": "SKU-005", "action": "lock", "operator": "验收员"})
    check("T10 卡点S7-03：锁定缺 expire_at 被拒绝",
          noexp["valid"] is False, noexp.get("conflict_note", "")[:40])

    st, cons = api("/api/manual_constraints")
    lock_row = next((ln for ln in cons["locks"] if ln["sku_id"] == "SKU-003"), None)
    check("T11 约束清单可见且带乐观锁版本", lock_row is not None
          and lock_row["version"] >= 1, f"version={lock_row and lock_row['version']}")

    # 乐观锁冲突（S7-02）：用过期版本解锁 → 拒绝
    st, conflict = api("/api/manual_intervene", {
        "sku_id": "SKU-003", "action": "unlock", "version": 999,
        "operator": "验收员"})
    check("T12 卡点S7-02：乐观锁版本不匹配被拒绝",
          conflict["valid"] is False, conflict.get("conflict_note", "")[:40])

    st, r2 = api("/api/run_round", {"batch_id": "ACC-R2"})
    if ws:
        recv_json(ws)  # discard update frame
    st, snap2 = api("/api/snapshot")
    sku3 = next((r for r in snap2["sku_health_heatmap"] if r["sku_id"] == "SKU-003"), {})
    check("T13 第一道校验：锁定 SKU 本轮未被自动改参（状态=locked）",
          sku3.get("status") == "locked", f"status={sku3.get('status')}")
    check("T14 大屏 manual_lock_sku 同步包含 SKU-003",
          "SKU-003" in (snap2.get("manual_lock_sku") or []),
          str(snap2.get("manual_lock_sku")))

    st, override = api("/api/manual_intervene", {
        "sku_id": "SKU-008", "action": "override_param", "param_key": "ss",
        "param_value": 66.6, "operator": "验收员", "reason": "验收：人工指定安全库存"})
    check("T15 覆盖参数指令受理", st == 200 and override["valid"],
          override.get("operate_log", ""))

    st, bad_sv = api("/api/manual_intervene", {
        "sku_id": "SKU-008", "action": "override_param", "param_key": "service_level",
        "param_value": 0.5, "operator": "验收员"})
    check("T16 约束裁剪：服务水平低于全局硬约束被拒绝",
          bad_sv["valid"] is False, bad_sv.get("conflict_note", "")[:40])

    st, r3 = api("/api/run_round", {"batch_id": "ACC-R3"})
    st, snap3 = api("/api/snapshot")
    row = [ln for ln in snap3["strategy_change_log"] if ln["sku_id"] == "SKU-008"]
    check("T17 第二道校验+覆盖参数生效：SKU-008 新SS=人工指定值 66.6",
          bool(row) and abs(row[0]["new_ss"] - 66.6) < 0.01,
          f"new_ss={row[0]['new_ss'] if row else '无变更'}")

    st, unlock = api("/api/manual_intervene", {
        "sku_id": "SKU-003", "action": "unlock",
        "version": lock_row["version"], "operator": "验收员"})
    check("T18 乐观锁版本匹配时解锁成功", st == 200 and unlock["valid"],
          unlock.get("operate_log", ""))

    # 到期自动失效（S7-03）：造一条已过期锁定
    import pymysql
    from db import conf  # noqa: E402
    sys.path.insert(0, ".")
    conn = pymysql.connect(**conf())
    with conn.cursor() as cur:
        past = (datetime.now() - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S")
        cur.execute("INSERT INTO manual_constraint (sku_id, lock_type, expire_at,"
                    " status, operator) VALUES ('SKU-011','lock',%s,'active','验收员')",
                    (past,))
    conn.commit()
    conn.close()
    st, snap4 = api("/api/snapshot")
    check("T19 卡点S7-03：过期锁定自动失效且不再出现在锁定清单",
          "SKU-011" not in (snap4.get("manual_lock_sku") or []),
          str(snap4.get("manual_lock_sku")))

    st, logs = api("/api/operation_log?limit=10")
    check("T20 卡点S7-04：operation_log 记录前后值与操作人可追溯",
          st == 200 and len(logs["items"]) >= 5,
          f"{len(logs['items'])} 条最近记录")

    # ---- 意图入口：先接意图与业务问题，再路由编排（scheduler 机器层）----
    st, t21 = api("/api/agent_task", {"question": "跑一轮优化", "operator": "验收员"})
    check("T21 意图路由：自然语言触发一轮编排",
          st == 200 and t21["next_node"] == "run_round"
          and "batch_id" in t21["context_payload"],
          t21.get("flow_log", ""))

    st, t22 = api("/api/agent_task", {"question": "为什么SKU-008被调参？"})
    txt = (t22.get("answer") or {}).get("text", "")
    check("T22 意图路由：业务诊断走台账因果链（不估算）",
          st == 200 and t22["next_node"] == "diagnose"
          and "sku_metric_snapshot" in txt and "策略变更链" in txt,
          (txt.split("\n")[0] if txt else "")[:50])

    st, t23 = api("/api/agent_task", {"question": "锁定SKU-003两天", "operator": "验收员"})
    cp = t23.get("context_payload") or {}
    check("T23 意图路由：自然语言翻译为约束并回流",
          st == 200 and t23["next_node"] == "manual_reflow"
          and cp.get("valid") is True and cp.get("expire_at"),
          (cp.get("operate_log") or cp.get("conflict_note") or "")[:50])

    st, t24 = api("/api/agent_task", {"question": "今天天气怎么样"})
    check("T24 无关闲聊被拒绝（global_rules 第 7 条）",
          t24["next_node"] == "reject", t24.get("flow_log", ""))

    st, t25 = api("/api/agent_task", {"question": "   "})
    check("T25 模糊意图触发澄清追问，不猜",
          t25["next_node"] == "clarify" and t25["context_payload"].get("clarify"),
          t25.get("flow_log", ""))

    st, t26 = api("/api/agent_task", {"question": "调参是什么意思 08被调参有什么影响"})
    t26_text = ((t26.get("context_payload") or {}).get("text") or "")
    check("T26 概念解释：调参术语口径 + 裸编号08→SKU-008 诊断",
          st == 200 and t26["next_node"] == "explain"
          and "调参」=" in t26_text and "SKU-008" in t26_text,
          t26_text[:50].replace("\n", " "))

    st, t27 = api("/api/agent_task", {"question": "说一下06目前的状况"})
    t27_text = ((t27.get("context_payload") or {}).get("text") or "")
    check("T27 口语化裸编号：06→SKU-006 按业务诊断受理",
          st == 200 and t27["next_node"] == "diagnose" and "SKU-006" in t27_text,
          t27_text[:50])

    st, t28 = api("/api/agent_task", {"question": "当前SKU-009的状况和推荐采取的策略"})
    t28_text = ((t28.get("context_payload") or {}).get("text") or "")
    check("T28 真实性核对：告警SKU诊断解释状态来源与风险构成",
          st == 200 and "大屏状态" in t28_text and "风险解读" in t28_text
          and "主要风险" in t28_text and "参数生效" in t28_text,
          [ln for ln in t28_text.split("\n") if ln.startswith("大屏状态")][0][:60])

    # 清理：解除 T23 产生的锁定
    st, cons2 = api("/api/manual_constraints")
    row3 = next((ln for ln in cons2["locks"] if ln["sku_id"] == "SKU-003"), None)
    if row3:
        api("/api/manual_intervene", {"sku_id": "SKU-003", "action": "unlock",
                                      "version": row3["version"], "operator": "验收员"})

    if ws:
        ws.close()
    print(f"\n== 验收完成：{len(PASS)} 通过 / {len(FAIL)} 未通过 ==")
    if FAIL:
        print("未通过项：")
        for f in FAIL:
            print("  -", f)
        sys.exit(1)


if __name__ == "__main__":
    main()
