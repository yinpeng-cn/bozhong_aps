#!/usr/bin/env python3
"""Inspect the normalized K3 snapshot through the Node-RED source adapter.

This utility intentionally has no K3 client and no K3 credentials. K3 login,
session creation and field mapping belong to ``integration/node-red``. The
utility is only a read-only diagnostic client for the adapter endpoint and is
kept here for operators who used the old script name.
"""
import json
import os
from pathlib import Path

import requests


ADAPTER_URL = os.getenv(
    "SOURCE_ADAPTER_URL", "http://127.0.0.1:9001/api/aps/production/full"
)
SOURCE_TOKEN = os.getenv("SOURCE_TOKEN", "").strip()
OUT = Path(os.getenv("K3_OUT", "kingdee_query_output"))


def main() -> None:
    if not SOURCE_TOKEN:
        raise SystemExit("请先在 Node-RED/适配器运行环境设置 SOURCE_TOKEN")
    response = requests.get(
        ADAPTER_URL,
        headers={"Authorization": f"Bearer {SOURCE_TOKEN}"},
        timeout=float(os.getenv("SOURCE_ADAPTER_TIMEOUT_SECONDS", "60")),
    )
    response.raise_for_status()
    payload = response.json()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "normalized_snapshot.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"标准化快照已保存到: {(OUT / 'normalized_snapshot.json').resolve()}")


if __name__ == "__main__":
    main()
