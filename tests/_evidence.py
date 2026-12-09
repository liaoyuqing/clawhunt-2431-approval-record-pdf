"""轻量证据记录器：把每个用例实测到的关键值写成 JSON 行，供 run_evidence.py 汇总。

只在设置了环境变量 EVIDENCE_CASES_FILE 时写入；未设置时是空操作，不影响正常 pytest。
所有值都由调用方在断言通过后传入，是真实实测值，不是手写估计。
"""
from __future__ import annotations

import json
import os


def record(case: str, **fields) -> None:
    path = os.environ.get("EVIDENCE_CASES_FILE")
    if not path:
        return
    line = {"case": case}
    line.update(fields)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, ensure_ascii=False) + "\n")
