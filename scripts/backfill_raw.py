"""后台补拉原始数据（临时脚本，正式的 ingest 模块完成后会被取代）。

只保存 Garmin 返回的原始 JSON，不做解析。以后正式程序可以直接导入这些文件，不用重新拉。
支持多账号：每个账号一个名字，数据放在 data/raw/<账号>/，token 放在 ~/.garminconnect-<账号>/。

用法：
    # 首次登录（本人在终端交互输入密码；家人的账号让她本人来输）
    .venv/bin/python scripts/backfill_raw.py --account wife --cn --login

    # 补拉（只用已保存的 token，不需要密码，可以放后台）
    .venv/bin/python scripts/backfill_raw.py --account me --cn --days 365

    中断后再运行会跳过已完成的天（最近 2 天总是重拉，因为 Garmin 可能补数据）。
    日志只记录数量和错误类型，不记录任何健康数值：data/raw/<账号>/backfill.log
"""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

ROOT = Path(__file__).resolve().parent.parent
DELAY_S = 1.5
CHUNK_DAYS = 28
log = logging.getLogger("backfill")


class Stop(Exception):
    """需要停止整次补拉的错误（认证失败、持续限流）。"""


class Fetcher:
    def __init__(self, api: Garmin, out: Path) -> None:
        self.api = api
        self.out = out
        self.ok = 0
        self.empty = 0
        self.failed = 0

    def call(self, label: str, fn: Callable[..., Any], *args: Any) -> Any:
        for attempt in range(4):
            time.sleep(DELAY_S + random.random() * 0.5)
            try:
                return fn(*args)
            except GarminConnectTooManyRequestsError:
                wait = 60 * 2**attempt
                log.warning("%s: 429 限流，%ds 后重试 (%d/3)", label, wait, attempt + 1)
                if attempt == 3:
                    raise Stop("持续被限流，稍后再运行") from None
                time.sleep(wait)
            except GarminConnectAuthenticationError as e:
                raise Stop(f"认证失败，请重新运行 --login：{type(e).__name__}") from None
            except GarminConnectConnectionError as e:
                # 404/204 之类：当天没有这类数据，当成空
                log.info("%s: %s", label, type(e).__name__)
                return None
        return None

    def save(self, kind: str, key: str, payload: Any) -> None:
        d = self.out / kind
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{key}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        if payload in (None, {}, []):
            self.empty += 1
        else:
            self.ok += 1

    def exists(self, kind: str, key: str) -> bool:
        return (self.out / kind / f"{key}.json").exists()


DAILY: dict[str, Callable[[Garmin, str], Any]] = {
    "hrv": lambda a, d: a.get_hrv_data(d),
    "stats": lambda a, d: a.get_stats(d),
    "sleep": lambda a, d: a.get_sleep_data(d),
    "heart_rates": lambda a, d: a.get_heart_rates(d),
    "nutrition": lambda a, d: a.get_nutrition_daily_food_log(d),
}


def login_interactive(account: str, is_cn: bool, tokenstore: str) -> None:
    print(f"账号名: {account}，区域: {'cn' if is_cn else 'global'}，token 保存到 {tokenstore}")
    email = input("Garmin 账号（邮箱/手机号）: ").strip()
    password = getpass.getpass("密码（不会显示）: ")
    api = Garmin(email, password, is_cn=is_cn, prompt_mfa=lambda: input("验证码: ").strip())
    api.login(tokenstore)
    print("✓ 登录成功，token 已保存。之后补拉不需要密码。")


def backfill(account: str, is_cn: bool, tokenstore: str, days: int) -> int:
    out = ROOT / "data" / "raw" / account
    out.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(out / "backfill.log", encoding="utf-8"),
                  logging.StreamHandler(sys.stdout)],
    )
    api = Garmin(is_cn=is_cn)
    try:
        api.login(tokenstore)
    except Exception as e:  # noqa: BLE001
        log.error("用已保存的 token 登录失败（%s），请先运行 --login", type(e).__name__)
        return 2

    f = Fetcher(api, out)
    today = date.today()
    start = today - timedelta(days=days - 1)
    log.info("开始补拉 %s：%s ~ %s（%d 天）", account, start, today, days)

    try:
        f.save("meta", "profile", f.call("profile", api.get_user_profile))
        f.save("meta", "devices", f.call("devices", api.get_devices))

        # 按块拉运动记录和体重
        activity_ids: list[str] = []
        s = start
        while s <= today:
            e = min(s + timedelta(days=CHUNK_DAYS - 1), today)
            key = f"{s}_{e}"
            acts = f.call(f"activities {key}", api.get_activities_by_date, s.isoformat(), e.isoformat())
            f.save("activities", key, acts)
            activity_ids += [str(a["activityId"]) for a in acts or [] if "activityId" in a]
            f.save("weigh_ins", key, f.call(f"weigh_ins {key}", api.get_weigh_ins, s.isoformat(), e.isoformat()))
            s = e + timedelta(days=1)
        log.info("运动记录 %d 条", len(activity_ids))

        for aid in activity_ids:
            if not f.exists("activity_hr_zones", aid):
                f.save("activity_hr_zones", aid,
                       f.call(f"zones {aid}", api.get_activity_hr_in_timezones, aid))

        # 每日数据，从新到旧拉，先拿到最有用的近期数据
        for i in range(days):
            d = (today - timedelta(days=i)).isoformat()
            recent = i < 2
            for kind, fn in DAILY.items():
                if recent or not f.exists(kind, d):
                    f.save(kind, d, f.call(f"{kind} {d}", fn, api, d))
            if i % 10 == 9:
                log.info("进度 %d/%d 天（有数据 %d，空 %d）", i + 1, days, f.ok, f.empty)
    except Stop as e:
        log.error("停止：%s。已完成的部分已保存，重新运行会从中断处继续。", e)
        return 1

    log.info("完成：有数据 %d 项，空 %d 项", f.ok, f.empty)
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", required=True, help="账号名，如 me / wife")
    region = ap.add_mutually_exclusive_group(required=True)
    region.add_argument("--cn", action="store_true")
    region.add_argument("--global", dest="glob", action="store_true")
    ap.add_argument("--tokenstore", help="默认 ~/.garminconnect-<账号>")
    ap.add_argument("--login", action="store_true", help="交互登录并保存 token")
    ap.add_argument("--days", type=int, default=365)
    args = ap.parse_args()

    tokenstore = args.tokenstore or str(Path(f"~/.garminconnect-{args.account}").expanduser())
    if args.login:
        login_interactive(args.account, args.cn, tokenstore)
        return
    sys.exit(backfill(args.account, args.cn, tokenstore, args.days))


if __name__ == "__main__":
    main()
