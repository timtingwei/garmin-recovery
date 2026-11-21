"""个人滚动基线（纯函数）。"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Baseline:
    mean: float
    sd: float  # 已应用标准差下限
    n: int


def baseline(
    values: Sequence[float | None],
    *,
    log: bool = False,
    sd_floor: float,
    min_days: int = 14,
) -> Baseline | None:
    """计算个人基线：有效值的均值和样本标准差（ddof=1）。

    公式：x_i = ln(v_i)（log=True 时）或 v_i；mean = Σx/n；sd = max(stdev(x), sd_floor)。
    有效值少于 min_days 时返回 None（基线建立中）。调用方负责只传"当天之前"的窗口。

    参考：Plews DJ et al. (2013) Training adaptation and heart rate variability in elite
    endurance athletes（ln rMSSD 与滚动基线）。
    """
    xs = [math.log(v) if log else float(v) for v in values if v is not None and (v > 0 or not log)]
    if len(xs) < min_days:
        return None
    sd = statistics.stdev(xs) if len(xs) > 1 else 0.0
    return Baseline(mean=statistics.fmean(xs), sd=max(sd, sd_floor), n=len(xs))
