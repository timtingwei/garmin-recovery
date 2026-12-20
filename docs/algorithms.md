# 算法说明（给人看的版本）

面向用户的算法说明以网页版为准：[src/garmin_recovery/web/static/algorithms.html](../src/garmin_recovery/web/static/algorithms.html)，
部署后在网页"我的 → 帮助 → 算法说明"打开（地址 `/algorithms.html`）。

修改任何指标的算法时，同时更新：
1. 对应函数的 docstring（公式和参考来源，AGENTS.md 要求）
2. 对应的规格文件（docs/specs/）
3. 上面的网页版说明（用大白话 + 例子）

各指标的规格：
- 恢复、负荷、睡眠需求：docs/specs/metrics.md
- 建议摄入、校准系数 k：docs/specs/nutrition-weight.md
- 预计达成天数：docs/specs/deficit-health.md
- 基础代谢（公式估算）、当天完整度、今日可吃额度、今日缺口、吃回比例、连续达成与缺口月历：docs/specs/deficit-streak.md（取代 deficit-health.md 中对应的公式）
