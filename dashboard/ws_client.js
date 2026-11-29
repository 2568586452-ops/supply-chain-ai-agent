// dashboard/ws_client.js — 第七步大屏 WS 客户端
// 落地教程 9.2 推送策略：
//  - 首屏 HTTP 全量快照（不依赖 WS）
//  - WS 收聚合增量（dashboard_update）
//  - 断线自动重连，重连成功后再拉一次全量（S6-02：防重连窗口丢数据）
//  - 渲染节流：最多 500ms 一帧，避免高频重绘（S6-01）
//  - 按 schema_version 做兼容分支（S6-04）
(function () {
  const HTTP_SNAPSHOT = location.origin + "/api/snapshot";
  const WS_URL = (location.protocol === "https:" ? "wss://" : "ws://") +
    location.host + "/ws/dashboard";

  const state = {
    snapshot: null,          // 最近一次全量数据
    connected: false,
    lastPayloadAt: null,
    alerts: [],
    opLogs: [],
  };

  let ws = null;
  let retry = 0;
  let renderDirty = false;
  const listeners = { message: [], status: [] };

  function emit(evt, data) { (listeners[evt] || []).forEach((fn) => fn(data)); }

  function on(evt, fn) { listeners[evt].push(fn); }

  function isSupported(v) {
    // S6-04：前端按 schema_version 做兼容分支，不认识的版本给出提示
    return typeof v === "string" && v.startsWith("1.");
  }

  function markDirty() {
    renderDirty = true;
  }

  setInterval(() => {
    if (renderDirty) { renderDirty = false; emit("message", state.snapshot); }
  }, 500);

  // ---- 首屏与重连的全量兜底（表16 第 1、4 行）----
  async function pullSnapshot(reason) {
    try {
      const res = await fetch(HTTP_SNAPSHOT, { cache: "no-store" });
      const data = await res.json();
      if (!isSupported(data.schema_version)) {
        pushAlert("error", `快照 schema_version=${data.schema_version} 前端不支持`);
        return;
      }
      data.type = "snapshot";
      applySnapshot(data);
      markDirty();
    } catch (e) {
      pushAlert("error", `全量快照拉取失败（${reason}）：${e.message}`);
    }
  }

  function applySnapshot(data) {
    state.snapshot = data;
    state.lastPayloadAt = new Date();
  }

  function mergeUpdate(msg) {
    // 增量合并：heatmap 按 sku_id 覆盖，其余整块替换
    const cur = state.snapshot || { sku_health_heatmap: [] };
    const idx = new Map(cur.sku_health_heatmap.map((r) => [r.sku_id, r]));
    (msg.sku_health_heatmap || []).forEach((r) => idx.set(r.sku_id, r));
    state.snapshot = {
      schema_version: msg.schema_version,
      type: "snapshot",
      batch_id: msg.batch_id || cur.batch_id,
      pushed_at: msg.pushed_at,
      summary: msg.summary || cur.summary,
      sku_health_heatmap: Array.from(idx.values()),
      strategy_change_log: msg.strategy_change_log || cur.strategy_change_log,
      risk_sku_top: msg.risk_sku_top || cur.risk_sku_top,
      simulation_compare: msg.simulation_compare || cur.simulation_compare,
      manual_lock_sku: msg.manual_lock_sku || cur.manual_lock_sku,
      summary_text: msg.summary_text || cur.summary_text,
    };
    state.lastPayloadAt = new Date();
  }

  function pushAlert(level, message, detail) {
    state.alerts.unshift({
      level, message, detail: detail || {},
      at: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
    });
    if (state.alerts.length > 30) state.alerts.pop();
    emit("message", state.snapshot);
  }

  // ---- WebSocket 生命周期 ----
  function connect() {
    try { ws = new WebSocket(WS_URL); } catch (e) { scheduleReconnect(); return; }

    ws.onopen = () => {
      state.connected = true; retry = 0;
      emit("status", true);
      pullSnapshot("重连补拉全量");   // S6-02：重连即拉全量，防窗口丢失
    };
    ws.onmessage = (ev) => {
      let msg; try { msg = JSON.parse(ev.data); } catch { return; }
      if (!isSupported(msg.schema_version)) {
        pushAlert("error", `payload schema_version=${msg.schema_version} 前端不支持`);
        return;
      }
      switch (msg.type) {
        case "snapshot":          applySnapshot(msg); break;
        case "dashboard_update":  mergeUpdate(msg); break;
        case "manual_update":
          if (state.snapshot) state.snapshot.manual_lock_sku = msg.manual_lock_sku;
          break;
        case "alert":
          pushAlert(msg.alert_type === "sim_fail" ? "warn" : "info",
            msg.message, msg.detail);
          fetchOpLogs();
          break;
        default: break;
      }
      markDirty();
    };
    ws.onclose = () => { state.connected = false; emit("status", false); scheduleReconnect(); };
    ws.onerror = () => { try { ws.close(); } catch {} };
  }

  function scheduleReconnect() {
    const delay = Math.min(1000 * 2 ** retry, 10000);
    retry += 1;
    setTimeout(connect, delay);
  }

  async function fetchOpLogs() {
    try {
      const res = await fetch(location.origin + "/api/operation_log?limit=20", { cache: "no-store" });
      const data = await res.json();
      state.opLogs = data.items || [];
      markDirty();
    } catch { /* 忽略 */ }
  }

  // ---- 大屏提交人工干预（第八步入口）----
  async function submitIntervention(payload) {
    const res = await fetch(location.origin + "/api/manual_intervene", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    fetchOpLogs();
    return { ok: res.ok, data };
  }

  async function loadConstraints() {
    const res = await fetch(location.origin + "/api/manual_constraints", { cache: "no-store" });
    return res.json();
  }

  connect();
  pullSnapshot("首屏加载");
  fetchOpLogs();

  window.DashboardWS = { state, on, submitIntervention, loadConstraints, pullSnapshot };
})();
