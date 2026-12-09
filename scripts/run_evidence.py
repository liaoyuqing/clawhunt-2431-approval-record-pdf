"""跑四组 AC 测试并把机器可读证据写到 reports/。

每个 AC 一个日志文件（pytest -v 原始输出 + 该组用例实测关键值 JSON 行）；
再汇总 summary.json（测试数、退出码、样例 PDF 大小与 SHA-256、Python 版本），
所有数值都是本脚本现算，不手写。

用法：python scripts/run_evidence.py                       # 默认 SQLite（零依赖可复现）
      EVIDENCE_DIR=reports/pg16 SALES_TEST_PG_URL=... python scripts/run_evidence.py   # PG16
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORTS = os.environ.get("EVIDENCE_DIR") or os.path.join(ROOT, "reports")
SAMPLE = os.path.join(ROOT, "samples", "approval_record_sample.pdf")

ACS = [
    ("ac1-attachment", "tests/test_ac1_attachment.py"),
    ("ac2-pdf", "tests/test_ac2_pdf.py"),
    ("ac3-version", "tests/test_ac3_version.py"),
    ("ac4-integrity", "tests/test_ac4_integrity.py"),
]


_SECRETS: list[str] = []


def _register_secret(value: str) -> None:
    if value and value not in _SECRETS:
        _SECRETS.append(value)


def _sanitize(text: str) -> str:
    # Redact DB passwords and any password=... fragment so evidence logs never leak secrets.
    import re as _re

    for secret in _SECRETS:
        text = text.replace(secret, '***')
    text = _re.sub('password=[^\\s\'"]+', 'password=***', text)
    return text


def _run(cmd: list[str], cases_file: str) -> tuple[int, str]:
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env["EVIDENCE_CASES_FILE"] = cases_file
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", env=env)
    out = _sanitize((proc.stdout or "") + (proc.stderr or ""))
    return proc.returncode, out


def _parse(out: str) -> dict:
    passed = failed = skipped = 0
    m = re.search(r"(\d+) passed", out)
    if m:
        passed = int(m.group(1))
    m = re.search(r"(\d+) failed", out)
    if m:
        failed = int(m.group(1))
    m = re.search(r"(\d+) skipped", out)
    if m:
        skipped = int(m.group(1))
    return {"passed": passed, "failed": failed, "skipped": skipped}


def _read_cases(cases_file: str) -> list[dict]:
    rows = []
    if os.path.exists(cases_file):
        with open(cases_file, encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if raw:
                    rows.append(json.loads(raw))
    return rows


def main() -> int:
    os.makedirs(REPORTS, exist_ok=True)
    # 登记连接串里的口令，供日志脱敏（口令只在内存，不落盘）。
    import urllib.parse as _up

    _pg = os.environ.get("SALES_TEST_PG_URL") or ""
    if "://" in _pg:
        _auth = _pg.split("://", 1)[1].split("@", 1)[0]
        if ":" in _auth:
            _register_secret(_up.unquote(_auth.split(":", 1)[1]))
    _db = os.environ.get("SALES_DATABASE_URL") or ""
    if "://" in _db:
        _auth2 = _db.split("://", 1)[1].split("@", 1)[0]
        if ":" in _auth2:
            _register_secret(_up.unquote(_auth2.split(":", 1)[1]))
    backend = "postgresql16" if os.environ.get("SALES_TEST_PG_URL") else "sqlite"
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "backend": backend,
        "python_version": sys.version.split()[0],
        "acs": {},
    }
    overall_rc = 0
    total_passed = total_failed = total_skipped = 0
    tmp = tempfile.mkdtemp(prefix="evidence_")
    for name, path in ACS:
        cases_file = os.path.join(tmp, name + ".jsonl")
        rc, out = _run([sys.executable, "-m", "pytest", "-v", "-p", "no:cacheprovider", path], cases_file)
        cases = _read_cases(cases_file)
        log_path = os.path.join(REPORTS, name + ".log")
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write(out)
            fh.write("\n# ---- machine-readable measured cases (this run) ----\n")
            for c in cases:
                fh.write(json.dumps(c, ensure_ascii=False) + "\n")
        stats = _parse(out)
        summary["acs"][name] = {"exit_code": rc, **stats,
                                "log": os.path.basename(REPORTS) + "/" + name + ".log",
                                "cases": cases}
        total_passed += stats["passed"]
        total_failed += stats["failed"]
        total_skipped += stats["skipped"]
        if rc != 0:
            overall_rc = rc
        print(f"[{name}] exit={rc} passed={stats['passed']} failed={stats['failed']} skipped={stats['skipped']} cases={len(cases)}")

    summary["totals"] = {
        "passed": total_passed,
        "failed": total_failed,
        "skipped": total_skipped,
        "exit_code": overall_rc,
    }

    if os.path.exists(SAMPLE):
        data = open(SAMPLE, "rb").read()
        summary["sample_pdf"] = {
            "path": "samples/approval_record_sample.pdf",
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }

    with open(os.path.join(REPORTS, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)
    print("summary:", json.dumps(summary["totals"], ensure_ascii=False))
    print("sample_pdf:", summary.get("sample_pdf"))
    return overall_rc


if __name__ == "__main__":
    raise SystemExit(main())