"""把真实 JSON 脱敏成"只有结构、没有真实数值"的样例，给 Tester 和 Reviewer 使用。

数字 -> 0，字符串 -> "<str>"（日期/时间类保留格式但换成固定值），列表只保留前 2 项。
输出到 tests/fixtures/structure/，可以提交进 Git。

用法：
    .venv/bin/python scripts/redact_fixtures.py                 # 默认读 data/raw/me
    .venv/bin/python scripts/redact_fixtures.py data/raw/wife
每类数据取文件名排序最靠后、且内容非空的一份。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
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


def latest_non_empty(d: Path) -> Path | None:
    for p in sorted(d.glob("*.json"), reverse=True):
        data = json.loads(p.read_text(encoding="utf-8"))
        if data not in (None, {}, []):
            return p
    return None


def main() -> None:
    src = ROOT / (sys.argv[1] if len(sys.argv) > 1 else "data/raw/me")
    if not src.is_dir():
        sys.exit(f"{src} 不存在")
    DST.mkdir(parents=True, exist_ok=True)
    for kind_dir in sorted(p for p in src.iterdir() if p.is_dir()):
        if kind_dir.name == "meta":
            files = sorted(kind_dir.glob("*.json"))
        else:
            one = latest_non_empty(kind_dir)
            files = [one] if one else []
        for f in files:
            name = f.stem if kind_dir.name == "meta" else kind_dir.name
            out = DST / f"{name}.json"
            data = json.loads(f.read_text(encoding="utf-8"))
            out.write_text(json.dumps(redact(data), ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
            print(f"✓ {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
