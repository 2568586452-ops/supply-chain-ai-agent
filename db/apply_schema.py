#!/usr/bin/env python3
"""Apply db/schema.sql to the MySQL instance configured in skill-api/.env.

Usage:  python db/apply_schema.py   (from the repository root, or `make db-init`)
"""
import os
import sys

import pymysql
from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(ROOT, "skill-api", ".env"))


def main() -> int:
    schema_path = os.path.join(ROOT, "db", "schema.sql")
    with open(schema_path, encoding="utf-8") as f:
        sql = f.read()

    conn = pymysql.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER", "root"),
        password=os.getenv("DB_PASSWORD", ""),
        charset="utf8mb4",
    )
    try:
        with conn.cursor() as cur:
            for statement in [s.strip() for s in sql.split(";") if s.strip()]:
                cur.execute(statement)
        conn.commit()
        cur.execute("SHOW TABLES IN inventory_agent")
        tables = [row[0] if not isinstance(row, dict) else next(iter(row.values()))
                  for row in cur.fetchall()]
        print("schema applied. tables:", ", ".join(tables))
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
