"""可行性探测：验证当前 Garmin 账号能否拉到 HRV、静息心率、睡眠数据。

只在你自己的终端里运行。密码通过交互输入，不写入任何文件。
原始 JSON 存到 data/probe/（已被 .gitignore 忽略），方便以后查看字段。

用法：
    python3 -m venv .venv
    .venv/bin/pip install garminconnect==0.3.20
    .venv/bin/python scripts/probe_garmin.py --cn          # 中国区
    .venv/bin/python scripts/probe_garmin.py               # 国际区
"""

from __future__ import annotations

import argparse
import getpass
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from garminconnect import Garmin

OUT_DIR = Path(__file__).resolve().parent.parent / "data" / "probe"


def dig(obj: Any, *keys: str) -> Any:
    for k in keys:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(k)
    return obj


def hm(seconds: Any) -> str:
    if not isinstance(seconds, (int, float)):
        return "缺失"
    return f"{int(seconds) // 3600}h{int(seconds) % 3600 // 60:02d}m"


def save(name: str, payload: Any) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / f"{name}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def safe(label: str, fn: Any, *args: Any) -> Any:
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001 - 探测脚本，记录所有失败
        print(f"  ✗ {label} 请求失败: {type(e).__name__}: {e}")
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cn", action="store_true", help="使用中国区 (garmin.cn)")
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()

    region = "cn" if args.cn else "global"
    tokenstore = str(Path(f"~/.garminconnect-{region}").expanduser())

    print(f"区域: {region}，token 保存在 {tokenstore}")
    email = input("Garmin 账号（邮箱/手机号）: ").strip()
    password = getpass.getpass("密码（不会显示）: ")

    api = Garmin(
        email, password, is_cn=args.cn, prompt_mfa=lambda: input("验证码: ").strip()
    )
    api.login(tokenstore)
    print("✓ 登录成功\n")

    devices = safe("设备列表", api.get_devices) or []
    save("devices", devices)
    print("== 账号下的设备 ==")
    for d in devices:
        name = d.get("productDisplayName") or d.get("displayName") or d.get("partNumber")
        print(f"  - {name}")
    print()

    print("== 最近每日数据 ==")
    print(f"{'日期':<12}{'夜间HRV':>8}{'HRV状态':>12}{'静息心率':>8}"
          f"{'睡眠':>8}{'深睡':>7}{'REM':>7}{'睡眠分':>7}")
    ok = {"hrv": 0, "rhr": 0, "sleep": 0}
    for i in range(args.days, 0, -1):
        day = (date.today() - timedelta(days=i - 1)).isoformat()
        hrv = safe(f"{day} HRV", api.get_hrv_data, day)
        stats = safe(f"{day} 每日统计", api.get_stats, day)
        sleep = safe(f"{day} 睡眠", api.get_sleep_data, day)
        save(f"{day}", {"hrv": hrv, "stats": stats, "sleep": sleep})

        hrv_avg = dig(hrv, "hrvSummary", "lastNightAvg")
        hrv_status = dig(hrv, "hrvSummary", "status")
        rhr = dig(stats, "restingHeartRate")
        s = dig(sleep, "dailySleepDTO") or {}
        score = dig(s, "sleepScores", "overall", "value")

        ok["hrv"] += hrv_avg is not None
        ok["rhr"] += rhr is not None
        ok["sleep"] += s.get("sleepTimeSeconds") is not None
        print(f"{day:<12}{str(hrv_avg or '缺失'):>8}{str(hrv_status or '缺失'):>12}"
              f"{str(rhr or '缺失'):>8}{hm(s.get('sleepTimeSeconds')):>8}"
              f"{hm(s.get('deepSleepSeconds')):>7}{hm(s.get('remSleepSeconds')):>7}"
              f"{str(score or '缺失'):>7}")

    n = args.days
    print(f"\n结论: HRV {ok['hrv']}/{n} 天，静息心率 {ok['rhr']}/{n} 天，睡眠 {ok['sleep']}/{n} 天")
    print(f"原始 JSON 已保存到 {OUT_DIR}")


if __name__ == "__main__":
    main()
