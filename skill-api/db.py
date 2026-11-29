# skill-api/db.py — MySQL 连接与常用读写助手
import os
from contextlib import contextmanager

import pymysql
from dotenv import load_dotenv
from pymysql.cursors import DictCursor

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))


def conf() -> dict:
    return {
        "host": os.getenv("DB_HOST", "127.0.0.1"),
        "port": int(os.getenv("DB_PORT", "3306")),
        "user": os.getenv("DB_USER", "root"),
        "password": os.getenv("DB_PASSWORD", ""),
        "database": os.getenv("DB_NAME", "inventory_agent"),
        "charset": "utf8mb4",
        "autocommit": True,
        "cursorclass": DictCursor,
    }


@contextmanager
def get_conn():
    conn = pymysql.connect(**conf())
    try:
        yield conn
    finally:
        conn.close()


def fetch_all(sql: str, args=None) -> list[dict]:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall()


def fetch_one(sql: str, args=None):
    rows = fetch_all(sql, args)
    return rows[0] if rows else None


def execute(sql: str, args=None) -> tuple[int, int]:
    """返回 (rowcount, lastrowid)。"""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.rowcount, cur.lastrowid


def log_operation(batch_id: str, agent: str, action: str,
                  before_val, after_val) -> None:
    """operation_log 追溯：记录前后值与操作人（卡点 S7-04）。字典统一存 JSON。"""
    import json as _json

    def _ser(v):
        if v is None:
            return None
        if isinstance(v, (dict, list)):
            return _json.dumps(v, ensure_ascii=False)
        return str(v)

    execute(
        "INSERT INTO operation_log (batch_id, agent, action, before_val, after_val)"
        " VALUES (%s, %s, %s, %s, %s)",
        (batch_id, agent, action, _ser(before_val), _ser(after_val)),
    )
