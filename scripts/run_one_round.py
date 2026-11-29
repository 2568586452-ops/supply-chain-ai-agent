#!/usr/bin/env python3
"""Demo helper: trigger one optimization round against the local service.

Usage:
    python scripts/run_one_round.py --mock   # POST /api/run_round with a mock batch id
"""
import argparse
import json
import sys
import urllib.request

API_BASE = "http://127.0.0.1:8010"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mock", action="store_true", help="tag the batch as a demo run")
    parser.add_argument("--base", default=API_BASE, help="skill-api base url")
    parser.add_argument("--batch-id", default=None, help="explicit batch id")
    args = parser.parse_args()

    batch_id = args.batch_id or ("DEMO-" + __import__("datetime").datetime.now().strftime("%Y%m%d-%H%M%S"))
    body = json.dumps({"batch_id": batch_id}).encode()

    req = urllib.request.Request(
        args.base.rstrip("/") + "/api/run_round",
        data=body, method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        result = json.load(resp)

    print("batch:", result.get("batch_id"))
    print(json.dumps(result.get("summary", {}), ensure_ascii=False, indent=2))
    print("pushed to dashboard clients:", result.get("pushed_to_clients"))
    print("dashboard:", args.base.rstrip("/") + "/dashboard/index.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())
