# skill-api/intent.py — 用户意图入口层（scheduler 调度 Agent 的机器执行层）
#
# 优化点（对应教程 1.1/7.2）：数据不能直接灌进编排流水线，必须先接收用户意图
# 与业务问题，由调度层路由分发，本模块严禁执行任何库存业务计算（global_rules）。
#
# 路由分支（符合 scheduler.md / global_rules.md）：
#   constraint  → manual_reflow：自然语言 → 结构化约束（manual_constraint）
#   run_round   → 触发一轮 workflow 编排（cron 的对话替身）
#   diagnose    → 业务诊断：基于台账与计算 skill 输出因果链路，禁止自己估算
#   report      → 库存概览摘要（台账口径）
#   off_topic   → 无关闲聊，拒绝（global_rules 第 7 条）
#   ambiguous   → 模糊意图，追问澄清，不猜
#
# 输出统一遵循 scheduler.md 的固定结构化 Output Schema：
#   { "next_node", "context_payload", "flow_log", "fuse_flag" }
import re
from datetime import datetime, timedelta

from db import fetch_all, fetch_one
from manual import submit_intervention

DURATION_UNITS = {"天": 1, "日": 1, "小时": 0, "周": 7}
PARAM_KEY_MAP = [
    (r"安全库存|ss", "ss"),
    (r"再订货点|rop", "rop"),
    (r"服务水平|service", "service_level"),
    (r"最小订货量|moq", "moq"),
]
RUN_WORDS = ["跑一轮", "优化一轮", "执行一轮", "重新计算", "立即优化", "开始巡检",
             "跑批", "巡检一轮", "触发优化"]
DIAG_WORDS = ["为什么", "诊断", "分析一下", "解释", "怎么回事", "啥情况", "什么原因",
              "什么情况", "什么影响", "影响是什么", "影响"]
REPORT_WORDS = ["概览", "报告", "现状", "状况", "健康度", "总结", "整体情况",
                "怎么样了", "情况怎么样", "说一下", "讲一下", "看看"]
EXPLAIN_WORDS = ["什么意思", "啥意思", "是什么意思", "是什么", "含义", "代表什么",
                 "是什么概念"]
LOCK_WORDS = ["锁定", "锁住", "冻结", "暂停优化"]
UNLOCK_WORDS = ["解锁", "解除锁定", "恢复优化", "取消锁定", "解冻"]
OVERRIDE_WORDS = ["覆盖", "指定", "强制", "人工设置", "改成"]
CAPACITY_WORDS = ["放开", "扩容", "增加仓容", "临时放开"]
# 裸编号（如「06」指 SKU-006）仅在出现这些业务语境词时才推断，避免误抓普通数字
DOMAIN_HINTS = ["调参", "漂移", "呆滞", "缺货", "周转", "库存", "安全库存", "补货",
                "策略", "状况", "情况", "诊断", "优化", "锁定", "解锁", "覆盖",
                "仓容", "服务水平", "仿真", "批次"]

# 业务术语表（系统自身业务定义，静态口径，非模型估算）
GLOSSARY = {
    "调参": "「调参」= 智能体对策略参数（安全库存 ss、再订货点 rop 等）的自动再计算："
           "监测层发现某 SKU 需求漂移（CV/均值/标准差超出基线阈值）后，寻优层基于最近需求"
           "窗口重算参数，再经蒙特卡洛仿真对比——只有新策略成本更低且服务水平不下降才写入"
           "strategy_version 生效；被人工锁定的 SKU 不会被自动调参。",
    "安全库存": "安全库存（ss）= 为吸收需求波动与提前期不确定性而持有的缓冲库存，"
             "由服务水平和需求标准差推导，是 strategy_version 台账记录的核心参数。",
    "漂移": "需求漂移 = 最近窗口的需求分布（均值/标准差）相对基线窗口显著偏离，"
          "由监测 Agent 按 SKU 判定并打 drift_flag，是触发自动调参的前提。",
    "呆滞": "呆滞 = 长期低周转、占用库存资金的 SKU，按 slow_moving_ratio 识别，"
          "高风险时进入告警并建议人工处理。",
    "服务水平": "服务水平 = 不缺货满足需求的概率目标（A/B/C 类分别为 0.98/0.95/0.90），"
             "是全局硬约束，人工覆盖参数不得低于它。",
    "仿真": "仿真 = 蒙特卡洛库存模拟，对比新旧策略的成本与服务水平，"
          "通过才允许策略变更落库，是寻优层第二道校验。",
    "锁定": "锁定 = 人工干预指令（manual_constraint.lock），锁定后该 SKU 暂停自动优化，"
          "必须填写到期时间，到期自动失效，全程记 operation_log 可追溯。",
    "乐观锁": "乐观锁 = 并发控制机制：每条约束带版本号 version，解锁/修改时"
            "按 version 校验，版本不符拒绝提交，防止两处同时改同一条约束。",
}



def _find_sku(text: str):
    m = re.search(r"SKU[-_]?\s*(\d{1,4})", text, re.I)
    if not m:
        return None
    return f"SKU-{int(m.group(1)):03d}"


def _find_bare_sku(text: str):
    """口语化裸编号推断：「说一下06目前的状况」「08被调参有什么影响」中的 06/08。

    仅当句中出现业务语境词（DOMAIN_HINTS）时才推断为 SKU 编号，
    且编号限定 1~2 位（当前 SKU 池为 SKU-001~012），避免误抓普通数字。
    """
    if not any(w in text for w in DOMAIN_HINTS):
        return None
    # 排除显式 SKU-xxx 写法与日期/纯数字参数等场景
    if re.search(r"SKU[-_]?\s*\d", text, re.I):
        return None
    candidates = re.findall(r"(?<![\d.\-])0?\d{1,2}(?![\d.%])", text)
    nums = [int(c) for c in candidates if 1 <= int(c) <= 12]
    if len(nums) != 1:  # 有歧义（多个编号）就宁可澄清也不猜
        return None
    return f"SKU-{nums[0]:03d}"


CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
          "七": 7, "八": 8, "九": 9, "十": 10}


def _find_duration(text: str):
    m = re.search(r"(\d+|[一二两三四五六七八九十]+)\s*(分钟|小时|天|日|周)", text)
    if not m:
        return None
    raw = m.group(1)
    n = int(raw) if raw.isdigit() else CN_NUM.get(raw)
    if not n:
        return None
    unit = m.group(2)
    delta = {"分钟": timedelta(minutes=n), "小时": timedelta(hours=n),
             "天": timedelta(days=n), "日": timedelta(days=n),
             "周": timedelta(weeks=n)}[unit]
    return delta


def _find_param(text: str):
    for pat, key in PARAM_KEY_MAP:
        if re.search(pat, text, re.I):
            m = re.search(r"(\d+\.?\d*)", text.split(pat.split('|')[0], 1)[-1])
            if not m:
                m = re.search(r"(?:为|到|=|设成|改成)\s*(\d+\.?\d*)", text)
            if m:
                return key, float(m.group(1))
    return None, None


def classify_intent(text: str) -> dict:
    """纯路由，无业务逻辑。返回 task_type / sku_id / route 建议与追问话术。"""
    text = (text or "").strip()
    if not text:
        return {"task_type": "ambiguous", "sku_id": None,
                "clarify": "请输入具体的指令或业务问题，例如：跑一轮优化 / "
                           "为什么SKU-008被调参 / 锁定SKU-003两天"}
    sku = _find_sku(text) or _find_bare_sku(text)

    if any(w in text for w in UNLOCK_WORDS):
        return {"task_type": "constraint", "action": "unlock", "sku_id": sku}
    if any(w in text for w in LOCK_WORDS):
        return {"task_type": "constraint", "action": "lock", "sku_id": sku}
    if any(w in text for w in OVERRIDE_WORDS):
        return {"task_type": "constraint", "action": "override_param", "sku_id": sku}
    if any(w in text for w in CAPACITY_WORDS):
        return {"task_type": "constraint", "action": "open_capacity", "sku_id": sku}
    if any(w in text for w in RUN_WORDS):
        return {"task_type": "run_round", "sku_id": None}

    # 业务概念解释：调参是什么意思 / XX是什么 —— 系统自身业务的定义说明
    if any(w in text for w in EXPLAIN_WORDS):
        term = next((t for t in GLOSSARY if t in text), None)
        return {"task_type": "explain", "sku_id": sku if term else None, "term": term}

    if any(w in text for w in DIAG_WORDS):
        # 无 SKU 的影响/含义类提问（如「调参有什么影响」）优先给术语口径
        if sku is None and any(t in text for t in GLOSSARY):
            return {"task_type": "explain", "sku_id": None,
                    "term": next(t for t in GLOSSARY if t in text)}
        return {"task_type": "diagnose", "sku_id": sku}
    if any(w in text for w in REPORT_WORDS):
        # 带 SKU 的「说一下06目前的状况」按单点诊断处理；无 SKU 才走全局概览
        if sku:
            return {"task_type": "diagnose", "sku_id": sku}
        return {"task_type": "report", "sku_id": None}

    if sku:
        return {"task_type": "diagnose", "sku_id": sku,
                "clarify": f"检测到 SKU {sku}，已按业务诊断处理；"
                           f"如需锁定/调参请明确指令动词"}
    if re.search(r"库存|缺货|呆滞|周转|补货|安全库存|策略|漂移|调参", text):
        return {"task_type": "report", "sku_id": None}
    return {"task_type": "off_topic", "sku_id": None}


def nl_to_constraint(text: str, operator: str = "anonymous"):
    """manual_reflow 的自然语言翻译层：NL → 结构化约束 → submit_intervention。"""
    route = classify_intent(text)
    if route["task_type"] != "constraint":
        return {"valid": False, "conflict_note": "该语句未被识别为约束指令",
                "constraint_version": None, "change_content": None,
                "operate_log": None}
    sku = route.get("sku_id")
    if not sku:
        return {"valid": False, "conflict_note": "未识别到 SKU 编号，请带上，"
                "例如：锁定SKU-003两天", "constraint_version": None,
                "change_content": None, "operate_log": None}
    action = route["action"]
    body = {"sku_id": sku, "action": action, "operator": operator,
            "reason": "大屏自然语言指令：" + text}

    delta = _find_duration(text)
    if action in ("lock", "open_capacity"):
        if delta is None:
            delta = timedelta(days=7)  # 锁定必须带过期时间：缺省 7 天并在日志注明
            body["reason"] += "（未指明期限，默认 7 天，可解锁）"
        body["expire_at"] = (datetime.now() + delta).isoformat(timespec="seconds")
    if action == "override_param":
        key, value = _find_param(text)
        if key is None or value is None:
            return {"valid": False, "conflict_note":
                    "覆盖参数需说明字段与数值，例如：覆盖SKU-005安全库存为60",
                    "constraint_version": None, "change_content": None,
                    "operate_log": None}
        body["param_key"], body["param_value"] = key, value

    result = submit_intervention(body)
    if result["valid"] and body.get("expire_at"):
        result["expire_at"] = body["expire_at"]  # 顶层透出，方便大屏与验收断言
    result["flow_log"] = (f"intent→constraint: {text!r} → {action}/{sku}")
    return result


def diagnose(sku_id: str | None = None) -> dict:
    """业务诊断：全部取数来自台账与计算 skill，只组装因果链路，不做估算（rule 1）。"""
    batch_row = fetch_one(
        "SELECT batch_id FROM sku_metric_snapshot ORDER BY id DESC LIMIT 1")
    batch_id = batch_row["batch_id"] if batch_row else None
    if batch_id is None:
        return {"text": "台账为空：还没有跑过任何一轮批处理，请先触发一轮优化。",
                "sources": []}

    if sku_id is None:
        rows = fetch_all(
            "SELECT sku_id FROM strategy_version WHERE batch_id=%s"
            " ORDER BY ABS(cost_delta) DESC LIMIT 1", (batch_id,))
        sku_id = rows[0]["sku_id"] if rows else \
            fetch_one("SELECT sku_id FROM sku_metric_snapshot WHERE batch_id=%s"
                      " LIMIT 1", (batch_id,))["sku_id"]

    metric = fetch_one(
        "SELECT * FROM sku_metric_snapshot WHERE batch_id=%s AND sku_id=%s"
        " ORDER BY id DESC LIMIT 1", (batch_id, sku_id))
    baseline = fetch_one("SELECT * FROM sku_baseline WHERE sku_id=%s", (sku_id,))
    versions = fetch_all(
        "SELECT * FROM strategy_version WHERE sku_id=%s ORDER BY id DESC LIMIT 3",
        (sku_id,))
    cons = fetch_one(
        "SELECT lock_type, param_key, param_value, expire_at, status, operator"
        " FROM manual_constraint WHERE sku_id=%s AND status='active'"
        " ORDER BY id DESC LIMIT 1", (sku_id,))

    sources = []
    lines = [f"【{sku_id} 诊断 · 批次 {batch_id}】", ""]
    if metric:
        lines += [
            "▍现状指标",
            f"CV 变异系数：{metric['cv']}",
            f"缺货率：{metric['stockout_rate']}",
            f"周转天数：{metric['turnover_days']} 天",
            f"呆滞比例：{metric['slow_moving_ratio']}",
            f"漂移标记：{'有（触发调参）' if metric['drift_flag'] else '无'}",
            "",
        ]
        sources.append("sku_metric_snapshot")

    # 当前状态与风险解读（口径与 push.py 热力图完全一致，禁止自行推断）
    fail = fetch_one(
        "SELECT sku_id FROM strategy_version WHERE batch_id=%s AND sku_id=%s"
        " AND sim_pass=0 LIMIT 1", (batch_id, sku_id))
    locked = fetch_one(
        "SELECT id FROM manual_constraint WHERE sku_id=%s AND status='active'"
        " AND lock_type='lock' LIMIT 1", (sku_id,))
    if locked:
        status_desc = "locked（人工锁定中，暂停自动优化）"
    elif fail:
        status_desc = "alert（本轮策略变更仿真未通过，已转人工处理；此告警≠缺货告警）"
    elif metric and metric["drift_flag"]:
        status_desc = "changed（需求漂移，已自动调参）"
    else:
        status_desc = "normal（无需干预）"
    lines += ["▍风险解读", f"大屏状态：{status_desc}"]
    if metric:
        so = float(metric["stockout_rate"] or 0)
        sm = float(metric["slow_moving_ratio"] or 0)
        if so >= sm and so > 0:
            lines.append(f"主要风险：缺货（缺货率 {so:.1%}）")
        elif sm > 0:
            lines.append(f"主要风险：呆滞（呆滞比例 {sm:.1%}，周转 "
                         f"{metric['turnover_days']} 天）")
        else:
            lines.append("主要风险：无显著风险")
        lines.append(f"缺货风险：{'高' if so > 0.05 else '低'}（缺货率 {so}）")
    lines.append("")

    if baseline:
        lines += [
            "▍基线对照",
            f"基线需求均值 / 标准差：{baseline['base_mean']} / {baseline['base_std']}",
            f"提前期：{baseline['lt_mean']} ± {baseline['lt_std']} 天",
            "",
        ]
        sources.append("sku_baseline")
    if versions:
        v = versions[0]
        lines += [
            "▍策略变更链",
            f"最近触发原因：{v['trigger_reason']}",
            f"候选安全库存：{v['old_ss']} → {v['new_ss']}",
            f"仿真成本变化：{v['cost_delta']}",
            f"仿真结论：{'通过' if v['sim_pass'] else '未通过'}",
            f"参数生效：{'已生效' if v['sim_pass'] else '未生效（候选参数仅留档，转人工复核）'}",
        ]
        if len(versions) > 1:
            lines.append(f"历史版本：共 {len(versions)} 条")
        lines.append("")
        sources.append("strategy_version")
    else:
        lines += [
            "▍策略变更链",
            "该 SKU 无调参记录：未触发漂移阈值，或处于人工锁定中",
            "",
        ]
        sources.append("strategy_version")
    if cons:
        lines += [
            "▍人工约束",
            f"类型：{cons['lock_type']}"
            + (f"（{cons['param_key']} = {cons['param_value']}）" if cons['param_key'] else ""),
            f"状态：{cons['status']} · 操作人：{cons['operator']}",
        ]
        if cons["expire_at"]:
            lines.append(f"到期：{str(cons['expire_at'])[:16].replace('T', ' ')}")
        lines.append("")
        sources.append("manual_constraint")
    lines += [
        "以上数值全部取自台账与计算 skill 返回值，无估算。",
        f"—— 数据来源：{' · '.join(sources)} ——",
    ]
    return {"text": "\n".join(lines), "sources": sources, "sku_id": sku_id}


def report_summary() -> dict:
    """库存概览：台账口径的批次摘要。"""
    batch_row = fetch_one(
        "SELECT batch_id FROM sku_metric_snapshot ORDER BY id DESC LIMIT 1")
    if batch_row is None:
        return {"text": "台账为空：还没有跑过任何一轮批处理。", "sources": []}
    batch_id = batch_row["batch_id"]
    rows = fetch_all(
        "SELECT m.* FROM sku_metric_snapshot m"
        " JOIN (SELECT sku_id, MAX(id) AS mid FROM sku_metric_snapshot"
        "       WHERE batch_id=%s GROUP BY sku_id) t ON m.id=t.mid", (batch_id,))
    sv = fetch_all("SELECT sku_id, cost_delta, sim_pass FROM strategy_version"
                   " WHERE batch_id=%s", (batch_id,))
    locks = fetch_all("SELECT sku_id, expire_at FROM manual_constraint"
                      " WHERE status='active' AND lock_type='lock'")
    drift = sum(1 for r in rows if r["drift_flag"])
    passed = [r for r in sv if r["sim_pass"]]
    saving = sum(float(r["cost_delta"] or 0) for r in passed)
    text = (
        f"【批次 {batch_id} 概览】\n"
        f"SKU 总数：{len(rows)}\n"
        f"漂移 SKU：{drift}\n"
        f"自动调参：{len(passed)} 个\n"
        f"累计仿真节省成本：{round(saving, 2)}\n"
        f"人工锁定：{len(locks)} 个"
        + (f"（{', '.join(r['sku_id'] for r in locks)}）" if locks else "")
        + "\n—— 数据来源：sku_metric_snapshot · strategy_version"
          " · manual_constraint ——")
    return {"text": text,
            "sources": ["sku_metric_snapshot", "strategy_version", "manual_constraint"]}


def route_intent(text: str, operator: str = "anonymous") -> dict:
    """入口层总路由：返回 scheduler Output Schema + 分支执行结果。

    业务执行交给下游（编排/回流/台账），本函数不做任何库存计算。
    """
    route = classify_intent(text)
    task = route["task_type"]
    flow_log = f"scheduler: intent={task}"
    fuse = False

    if task == "ambiguous":
        return {"next_node": "clarify", "context_payload": {"clarify": route["clarify"]},
                "flow_log": flow_log + " → 需要澄清", "fuse_flag": False, "answer": None}
    if task == "off_topic":
        return {"next_node": "reject",
                "context_payload": {"reason": "本系统为后台运营型 Agent，仅响应库存业务"
                                             "（global_rules 第 7 条）"},
                "flow_log": flow_log + " → 拒绝闲聊", "fuse_flag": False, "answer": None}

    if task == "constraint":
        result = nl_to_constraint(text, operator)
        fuse = not result["valid"]
        return {"next_node": "manual_reflow", "context_payload": result,
                "flow_log": flow_log + f" → {result.get('operate_log') or result['conflict_note']}",
                "fuse_flag": fuse, "answer": result}

    if task == "diagnose":
        result = diagnose(route.get("sku_id"))
        return {"next_node": "diagnose", "context_payload": result,
                "flow_log": flow_log + f" → 诊断 {result.get('sku_id')}",
                "fuse_flag": False, "answer": result}

    if task == "explain":
        term = route.get("term")
        text_out = GLOSSARY.get(term) or "暂未收录该术语的口径定义，可换个说法或直接问某个 SKU 的状况。"
        sources = ["业务定义（GLOSSARY 静态口径）"]
        if route.get("sku_id"):
            d = diagnose(route["sku_id"])
            text_out += "\n\n—— 结合台账的现状 ——\n\n" + d["text"]
            sources += d.get("sources", [])
        return {"next_node": "explain", "context_payload": {"text": text_out,
                        "sources": sources},
                "flow_log": flow_log + f" → 术语解释「{term}」"
                + (f" + 诊断 {route['sku_id']}" if route.get("sku_id") else ""),
                "fuse_flag": False, "answer": None}

    if task == "report":
        result = report_summary()
        return {"next_node": "report", "context_payload": result,
                "flow_log": flow_log + " → 台账概览", "fuse_flag": False,
                "answer": result}

    # run_round：返回路由建议，由调用方（main.py）触发编排并广播大屏
    return {"next_node": "run_round", "context_payload": {},
            "flow_log": flow_log + " → 触发 workflow 编排一轮", "fuse_flag": False,
            "answer": None}
