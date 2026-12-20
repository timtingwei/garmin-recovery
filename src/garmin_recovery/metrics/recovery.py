"""恢复分（纯函数）。公式见 docs/specs/metrics.md 第 2 节。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from garmin_recovery.metrics.baseline import baseline

Zone = Literal["green", "yellow", "red"]

W_HRV, W_RHR, W_SLEEP = 0.60, 0.25, 0.15
HRV_SD_FLOOR = 0.05
RHR_SD_FLOOR = 1.0
RESP_SD_FLOOR = 0.1
RESP_ALERT_DELTA = 1.0


@dataclass(frozen=True)
class Recovery:
    score: int | None
    zone: Zone | None
    reason: str | None
    z_hrv: float | None
    z_rhr: float | None
    sleep_term: float
    hrv_range: tuple[float, float] | None
    rhr_range: tuple[float, float] | None
    alerts: tuple[str, ...]
    hrv_nights: int = 0  # 当天之前 30 天里有效 HRV（> 0）的晚数，由 report 层填入


def _phi(x: float) -> float:
    """标准正态累积分布函数 Φ(x)。"""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def zone_of(score: int) -> Zone:
    return "green" if score >= 67 else "yellow" if score >= 34 else "red"


def sleep_term(sleep_performance: float | None) -> float:
    """睡眠项 s = clamp((睡眠表现 − 0.85) / 0.10, −2, 1.5)；无睡眠数据时为 0。"""
    if sleep_performance is None:
        return 0.0
    return max(-2.0, min(1.5, (sleep_performance - 0.85) / 0.10))


def recovery(
    hrv: float | None,
    rhr: float | None,
    sleep_performance: float | None,
    resp: float | None,
    hrv_history: Sequence[float | None],
    rhr_history: Sequence[float | None],
    resp_history: Sequence[float | None],
) -> Recovery:
    """恢复分 0–100%，对个人基线计算。

    公式：
        z_hrv = (ln(HRV) − 基线均值[ln HRV]) / 基线标准差
        z_rhr = (静息心率 − 基线均值) / 基线标准差           （今日或基线缺失时为 0）
        s     = clamp((睡眠表现 − 0.85) / 0.10, −2, 1.5)
        综合  = 0.60·z_hrv − 0.25·z_rhr + 0.15·s
        恢复分 = clamp(round(100·Φ(综合)), 1, 99)；绿 ≥ 67，黄 34–66，红 ≤ 33
    今日没有 HRV → None（no_hrv）；HRV 基线不足 14 天 → None（baseline_building）。
    呼吸频率比 30 天均值高 ≥ 1.0 次/分时附带 resp_elevated 提醒（不影响分数）。

    参考：Plews DJ et al. (2013)，ln rMSSD 相对个人滚动基线的偏离；
    Φ 把加权 z 值映射到 0–100 的做法为本项目设计（docs/specs/metrics.md）。
    """
    s = sleep_term(sleep_performance)
    hb = baseline(hrv_history, log=True, sd_floor=HRV_SD_FLOOR)
    rb = baseline(rhr_history, sd_floor=RHR_SD_FLOOR)
    pb = baseline(resp_history, sd_floor=RESP_SD_FLOOR)

    hrv_range = (math.exp(hb.mean - hb.sd), math.exp(hb.mean + hb.sd)) if hb else None
    rhr_range = (rb.mean - rb.sd, rb.mean + rb.sd) if rb else None
    alerts: tuple[str, ...] = ()
    if resp is not None and pb is not None and resp - pb.mean >= RESP_ALERT_DELTA:
        alerts = ("resp_elevated",)

    def empty(reason: str) -> Recovery:
        return Recovery(None, None, reason, None, None, s, hrv_range, rhr_range, alerts)

    if hrv is None or hrv <= 0:
        return empty("no_hrv")
    if hb is None:
        return empty("baseline_building")

    z_hrv = (math.log(hrv) - hb.mean) / hb.sd
    z_rhr = (rhr - rb.mean) / rb.sd if rhr is not None and rb is not None else 0.0
    composite = W_HRV * z_hrv - W_RHR * z_rhr + W_SLEEP * s
    score = max(1, min(99, round(100 * _phi(composite))))
    return Recovery(score, zone_of(score), None, z_hrv, z_rhr, s, hrv_range, rhr_range, alerts)


def strain_target(recovery_score: int | None) -> tuple[float, float] | None:
    """按恢复分给出今日建议负荷区间：绿 14–18、黄 10–14、红 5–10；恢复分为 None 时不给建议。"""
    if recovery_score is None:
        return None
    return {"green": (14.0, 18.0), "yellow": (10.0, 14.0), "red": (5.0, 10.0)}[
        zone_of(recovery_score)
    ]
