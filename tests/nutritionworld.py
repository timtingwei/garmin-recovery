"""饮食与体重测试共用的辅助函数（docs/specs/nutrition-weight.md）。

在 webworld 的数据集（A "me" 上海 MALE，B "family" 伦敦 FEMALE，D = 2026-11-20）上补充：
覆盖消耗（daily_stats.total_kcal）、按天写饮食记录、写手动 / Garmin 称重，以及独立的参考实现
（EMA；weight-fix 起按间隔天数修正，见 ref_ema），用来计算期望值。不改变 webworld 的已有行为。

接口约定（Lead 确认）：
- garmin_recovery.metrics.energy：ema、calibration、suggested_intake（签名见规格）
- garmin_recovery.nutrition.store.NutritionStore(store)：方法第一个参数都是 account_id；
  不属于该账号的 ID 抛 KeyError
- garmin_recovery.report.energy：energy_day(store, account_id, day) -> EnergyDay、
  weight_series(store, account_id, start, end) -> list[WeightPoint]
存储层返回的行可以是 dict 或带属性的对象，测试统一用 g() 读取字段；日期字段可以是 date 或
ISO 字符串，统一用 str() 比较。
"""

from __future__ import annotations

import importlib
from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from typing import Any

from webworld import TZ_A, D, World, local_dt, utc_str

from garmin_recovery.ingest.parse import StatsRow, WeighInRow
from garmin_recovery.storage.db import Store

KCAL_PER_KG = 7700
ALPHA = 0.25
MEALS = ("breakfast", "lunch", "dinner", "snack")


def energy_mod() -> Any:
    return importlib.import_module("garmin_recovery.metrics.energy")


def report_energy() -> Any:
    return importlib.import_module("garmin_recovery.report.energy")


def nutrition_store(store: Store) -> Any:
    return importlib.import_module("garmin_recovery.nutrition.store").NutritionStore(store)


def g(obj: Any, key: str) -> Any:
    """读字段：dict / sqlite3.Row 用下标，dataclass 等对象用属性。"""
    if isinstance(obj, dict) or hasattr(obj, "keys"):
        return obj[key]
    return getattr(obj, key)


def ds(value: Any) -> str:
    """日期字段 → ISO 字符串（date 或字符串都可以）。"""
    return value.isoformat() if isinstance(value, date) else str(value)


def set_burn(store: Store, account_id: int, days: Iterable[date], kcal: int) -> None:
    """覆盖这些天的 daily_stats（total_kcal = kcal，其余字段固定）。"""
    store.upsert(
        account_id, [StatsRow(d, 55, 30, 90, 20, 8000, kcal, 600, kcal - 600) for d in days]
    )


def days_back(n: int, end: date = D) -> list[date]:
    """end 之前（含 end）的 n 天，升序。"""
    return [end - timedelta(days=k) for k in range(n - 1, -1, -1)]


def garmin_weigh_in(store: Store, account_id: int, ts_utc: str, kg: float) -> None:
    store.upsert(account_id, [WeighInRow(ts_utc, kg, None, "garmin")])


def morning_utc(day: date, tz: str = TZ_A, h: int = 7, m: int = 0) -> str:
    """账号本地时间 day h:m 对应的 UTC 字符串（FMT）。"""
    return utc_str(local_dt(tz, day, h, m))


def ref_ema(values: Sequence[float | None], alpha: float = ALPHA) -> list[float | None]:
    """参考实现（docs/specs/weight-fix.md 第 2 节，按间隔天数修正的指数平均）：

    trend_0 = 第一次称重；trend_i = trend_{i−1} + α_i (w_i − trend_{i−1})，
    α_i = 1 − (1 − α)^Δd_i，Δd_i = 本次与上一次称重相隔的天数（按 values 的下标）。
    None 沿用前值；每天都称时与旧定义（α_i = α）相同。
    """
    out: list[float | None] = []
    prev: float | None = None
    last = 0
    for i, v in enumerate(values):
        if v is not None:
            if prev is None:
                prev = v
            else:
                a_i = 1 - (1 - alpha) ** (i - last)
                prev = prev + a_i * (v - prev)
            last = i
        out.append(prev)
    return out


def ref_ema_old(values: Sequence[float | None], alpha: float = ALPHA) -> list[float | None]:
    """旧定义（nutrition-weight）：只在称重日移动 α，不看间隔天数。用来对比新旧算法。"""
    out: list[float | None] = []
    prev: float | None = None
    for v in values:
        if v is not None:
            prev = v if prev is None else prev + alpha * (v - prev)
        out.append(prev)
    return out


def linear_weights(
    ns: Any, account_id: int, first: date, last: date, start_kg: float, per_day: float
) -> dict[date, float]:
    """first … last 每天本地 07:00 手动称重一次，体重每天变化 per_day kg。返回 {日期: 体重}。"""
    out: dict[date, float] = {}
    d, n = first, 0
    while d <= last:
        kg = start_kg + n * per_day
        ns.add_weight(account_id, morning_utc(d), kg)
        out[d] = kg
        d += timedelta(days=1)
        n += 1
    return out


def log_days(ns: Any, account_id: int, intakes: dict[date, float]) -> None:
    """每天记一条午餐（servings=1）。"""
    for d, kcal in intakes.items():
        ns.add_log(account_id, d, "lunch", f"meal-{d.isoformat()}", kcal)


def energy_json(world: World, client: Any, day: date | None = None) -> dict[str, Any]:
    params = {"date": day.isoformat()} if day else {}
    r = client.get("/api/today", params=params)
    assert r.status_code == 200, r.text
    energy = r.json()["energy"]
    assert isinstance(energy, dict), energy
    return energy
