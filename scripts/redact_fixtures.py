"""把探测保存的真实 JSON 脱敏成"只有结构、没有真实数值"的测试样例。

数字 -> 0，字符串 -> "<str>"（日期/时间类字符串保留格式但换成固定值），列表只保留前 2 项。
输出到 tests/fixtures/structure/，可以提交进 Git，也可以给 AI 看。

用法：
    .venv/bin/python scripts/redact_fixtures.py            # 用 data/probe 里最新一天
    .venv/bin/python scripts/redact_fixtures.py 2026-11-18 # 指定日期
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "probe"
DST = ROOT / "tests" / "fixtures" / "structure"

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def redact(v: Any) -> Any:
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        return 0
    if isinstance(v, str):
        if DATE_RE.match(v):
            return "2000-01-01" + ("T00:00:00.0" if "T" in v else "")
        return "<str>"
    if isinstance(v, list):
        return [redact(x) for x in v[:2]]
    if isinstance(v, dict):
        return {k: redact(x) for k, x in v.items()}
    return "<unknown>"


def main() -> None:
    days = sorted(p for p in SRC.glob("????-??-??.json"))
    if not days:
        sys.exit(f"{SRC} 里没有探测数据，先运行 scripts/probe_garmin.py")
    src = SRC / f"{sys.argv[1]}.json" if len(sys.argv) > 1 else days[-1]

    DST.mkdir(parents=True, exist_ok=True)
    payload = json.loads(src.read_text(encoding="utf-8"))
    for kind, data in payload.items():
        out = DST / f"{kind}.json"
        out.write_text(json.dumps(redact(data), ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"✓ {out.relative_to(ROOT)}")

    devices = SRC / "devices.json"
    if devices.exists():
        out = DST / "devices.json"
        out.write_text(
            json.dumps(redact(json.loads(devices.read_text(encoding="utf-8"))),
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"✓ {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
