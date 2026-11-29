# skill-api/manual.py — 第八步：人工干预回流（manual_reflow Agent 的机器执行层）
#
# 教程第 10 章落地要点：
# 1. 四类指令：lock / unlock / override_param / open_capacity（表19）；
# 2. 锁定必须带 expire_at，到期自动失效并向大屏推提醒（卡点 S7-03）；
# 3. 约束表更新使用乐观锁 WHERE version=?（卡点 S7-02）；
# 4. operation_log 记录前后值与操作人（卡点 S7-04）；
# 5. 指令冲突自动校验，拒绝写入矛盾约束（manual_reflow.md）。
from datetime import datetime

from db import execute, fetch_all, fetch_one, log_operation

GLOBAL_MIN_SERVICE_LEVEL = float(__import__("os").getenv("GLOBAL_MIN_SERVICE_LEVEL", "0.90"))
ALLOWED_PARAM_KEYS = {"ss", "rop", "service_level", "moq"}
ALLOWED_ACTIONS = {"lock", "unlock", "override_param", "open_capacity"}


def validate_param_feasible(param_key: str, value: float) -> tuple[bool, str]:
    """约束可行性校验（纯函数，便于单元测试）：裁剪后参数必须落在可行域内。

    规则：
    - param_key 仅允许 ALLOWED_PARAM_KEYS；
    - 数值必须可解析且 > 0；
    - service_level 不得低于全局硬约束 GLOBAL_MIN_SERVICE_LEVEL，且必须 < 1
      （100% 服务水平意味着无限安全库存，物理上不可行）。
    """
    if param_key not in ALLOWED_PARAM_KEYS:
        return False, f"param_key 仅支持 {sorted(ALLOWED_PARAM_KEYS)}"
    try:
        value = float(value)
    except (TypeError, ValueError):
        return False, "param_value 必须是数字"
    if value <= 0:
        return False, "param_value 必须大于 0"
    if param_key == "service_level" and not GLOBAL_MIN_SERVICE_LEVEL <= value < 1:
        return False, f"service_level 必须在全局硬约束 [{GLOBAL_MIN_SERVICE_LEVEL}, 1) 内"
    return True, ""


def _now() -> datetime:
    return datetime.now()


def _iso(dt: datetime) -> str:
    """统一 ISO8601 字符串输出（S6-05：前端按本地时区格式化）。"""
    return dt.astimezone().isoformat(timespec="seconds")


def _parse_expire(expire_at):
    if expire_at is None or expire_at == "":
        return None
    if isinstance(expire_at, datetime):
        dt = expire_at
    else:
        dt = datetime.fromisoformat(str(expire_at).replace("Z", "+00:00"))
    if dt.tzinfo is not None:
        # 统一转本地 naive，与 MySQL DATETIME 及 _now() 口径一致
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def active_locks() -> list[dict]:
    return fetch_all(
        "SELECT id, sku_id, lock_type, param_key, param_value, expire_at,"
        " version, operator, created_at FROM manual_constraint"
        " WHERE status='active' AND lock_type='lock' AND expire_at > %s"
        " ORDER BY id DESC", (_now(),),
    )


def active_constraints() -> dict:
    """两层校验共用的约束池快照：locked SKU 集合 + 参数覆盖表。"""
    rows = fetch_all(
        "SELECT sku_id, lock_type, param_key, param_value, expire_at, version"
        " FROM manual_constraint WHERE status='active'"
        " AND (expire_at IS NULL OR expire_at > %s)", (_now(),),
    )
    locked = sorted({r["sku_id"] for r in rows if r["lock_type"] == "lock"})
    overrides: dict[str, dict] = {}
    for r in rows:
        if r["lock_type"] == "override_param" and r["param_key"]:
            overrides.setdefault(r["sku_id"], {})[r["param_key"]] = float(r["param_value"])
    return {"locked": locked, "overrides": overrides, "rows": rows}


def purge_expired_locks() -> list[str]:
    """到期自动失效：置 status=expired，返回本轮失效的 SKU（供大屏告警）。"""
    rows = fetch_all(
        "SELECT id, sku_id, lock_type, param_value, version FROM manual_constraint"
        " WHERE status='active' AND expire_at IS NOT NULL AND expire_at <= %s",
        (_now(),),
    )
    if not rows:
        return []
    for r in rows:
        execute("UPDATE manual_constraint SET status='expired', version=version+1"
                " WHERE id=%s AND version=%s", (r["id"], r["version"]))
        log_operation(None, "manual_reflow", "expire_auto_release",
                      {"sku_id": r["sku_id"], "lock_type": r["lock_type"],
                       "param_value": float(r["param_value"] or 0)},
                      {"status": "expired"})
    return sorted({r["sku_id"] for r in rows})


def _sku_exists(sku_id: str) -> bool:
    return fetch_one("SELECT sku_id FROM sku_baseline WHERE sku_id=%s", (sku_id,)) is not None


def submit_intervention(payload: dict) -> dict:
    """大屏人工干预入口。返回 manual_reflow.md 约定的固定结构化 Output Schema。"""
    sku_id = (payload.get("sku_id") or "").strip()
    action = (payload.get("action") or "").strip()
    operator = (payload.get("operator") or "anonymous").strip()
    reason = (payload.get("reason") or "").strip()
    param_key = (payload.get("param_key") or "").strip()
    param_value = payload.get("param_value")
    client_version = payload.get("version")

    def invalid(note):
        return {"valid": False, "constraint_version": None,
                "change_content": None, "conflict_note": note,
                "operate_log": None}

    if action not in ALLOWED_ACTIONS:
        return invalid(f"未知指令类型 {action}，仅支持 {sorted(ALLOWED_ACTIONS)}")
    if not sku_id:
        return invalid("sku_id 不能为空")
    if not _sku_exists(sku_id):
        return invalid(f"未知 SKU：{sku_id}（台账中无基线记录）")

    if action == "lock":
        # 锁定必填过期时间，防止误锁导致 SKU 永久冻结（S7-03）
        expire = _parse_expire(payload.get("expire_at"))
        if expire is None:
            return invalid("锁定指令必须填写 expire_at（防止永久冻结）")
        if expire <= _now():
            return invalid("expire_at 必须晚于当前时间")
        existing = fetch_one(
            "SELECT id FROM manual_constraint WHERE sku_id=%s AND status='active'"
            " AND lock_type='lock' AND expire_at > %s", (sku_id, _now()))
        if existing:
            return invalid(f"冲突：SKU {sku_id} 已存在生效中的锁定（id={existing['id']}），"
                           f"请先解除再重新锁定")
        _, rid = execute(
            "INSERT INTO manual_constraint (sku_id, lock_type, param_key, param_value,"
            " expire_at, status, version, operator, reason)"
            " VALUES (%s,'lock',NULL,NULL,%s,'active',1,%s,%s)",
            (sku_id, expire, operator, reason or "大屏锁定"))
        after = {"sku_id": sku_id, "lock_type": "lock", "expire_at": _iso(expire),
                 "status": "active", "operator": operator}
        log_operation(None, "manual_reflow", "manual_lock", None, after)
        return {"valid": True, "constraint_version": 1,
                "change_content": after, "conflict_note": "",
                "operate_log": f"{operator} 锁定 {sku_id} 至 {_iso(expire)}（id={rid}）"}

    if action == "unlock":
        row = fetch_one(
            "SELECT id, version, expire_at FROM manual_constraint"
            " WHERE sku_id=%s AND status='active' AND lock_type='lock'"
            " AND expire_at > %s", (sku_id, _now()))
        if not row:
            return invalid(f"冲突：SKU {sku_id} 当前没有生效中的锁定，无需解除")
        # 乐观锁：带版本更新，后写不覆盖先写（S7-02）
        if client_version is not None and int(client_version) != row["version"]:
            return invalid(f"乐观锁冲突：提交版本 {client_version} ≠ 数据库版本 {row['version']}，"
                           f"请刷新后重试")
        execute("UPDATE manual_constraint SET status='unlocked', version=version+1,"
                " expire_at=%s WHERE id=%s AND version=%s",
                (_now(), row["id"], row["version"]))
        after = {"sku_id": sku_id, "status": "unlocked", "operator": operator}
        log_operation(None, "manual_reflow", "manual_unlock",
                      {"id": row["id"], "version": row["version"]}, after)
        return {"valid": True, "constraint_version": row["version"] + 1,
                "change_content": after, "conflict_note": "",
                "operate_log": f"{operator} 解除 {sku_id} 的锁定（id={row['id']}）"}

    if action == "override_param":
        ok, note = validate_param_feasible(param_key, param_value)
        if not ok:
            return invalid(note)
        value = float(param_value)
        expire = _parse_expire(payload.get("expire_at"))  # 覆盖参数可为空 = 长期生效
        _, rid = execute(
            "INSERT INTO manual_constraint (sku_id, lock_type, param_key, param_value,"
            " expire_at, status, version, operator, reason)"
            " VALUES (%s,'override_param',%s,%s,%s,'active',1,%s,%s)",
            (sku_id, param_key, value, expire, operator, reason or "大屏覆盖参数"))
        after = {"sku_id": sku_id, "param_key": param_key, "param_value": value,
                 "expire_at": _iso(expire) if expire else None, "operator": operator}
        log_operation(None, "manual_reflow", "override_param", None, after)
        return {"valid": True, "constraint_version": 1, "change_content": after,
                "conflict_note": "",
                "operate_log": f"{operator} 覆盖 {sku_id}.{param_key}={value}"}

    # open_capacity：临时放开仓容，短期有效，到期自动失效（表19）
    try:
        value = float(param_value)
    except (TypeError, ValueError):
        return invalid("open_capacity 必须提供 param_value（放宽后的容量上限）")
    if value <= 0:
        return invalid("param_value（容量上限）必须大于 0")
    expire = _parse_expire(payload.get("expire_at"))
    if expire is None:
        return invalid("open_capacity 必须填写 expire_at（到期自动失效）")
    if expire <= _now():
        return invalid("expire_at 必须晚于当前时间")
    if not reason:
        return invalid("open_capacity 必须填写 reason（记录放开原因）")
    _, rid = execute(
        "INSERT INTO manual_constraint (sku_id, lock_type, param_key, param_value,"
        " expire_at, status, version, operator, reason)"
        " VALUES (%s,'open_capacity','capacity',%s,%s,'active',1,%s,%s)",
        (sku_id, value, expire, operator, reason))
    after = {"sku_id": sku_id, "capacity": value, "expire_at": _iso(expire),
             "operator": operator, "reason": reason}
    log_operation(None, "manual_reflow", "open_capacity", None, after)
    return {"valid": True, "constraint_version": 1, "change_content": after,
            "conflict_note": "",
            "operate_log": f"{operator} 对 {sku_id} 临时放开仓容 {value} 至 {_iso(expire)}"}


def list_active_constraints() -> dict:
    """供大屏干预面板渲染的生效约束清单。"""
    return {
        "locks": active_locks(),
        "constraints": active_constraints()["rows"],
        "checked_at": _iso(_now()),
    }
