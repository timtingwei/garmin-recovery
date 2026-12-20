# 规格：每日缺口目标、减重进度、健康习惯分（deficit-health）

- 状态：已完成（2026-11-22，PR #29 #31）
- 来源：2026-11-22 用户与 Lead 讨论确定
- 依赖：metrics、nutrition-weight、web（均已合并）
- 已被取代的部分："建议摄入"、"预计全天消耗"、"吃回比例"的公式由 docs/specs/deficit-streak.md 第 1 节取代（2026-12-20，PR #45）；界面上的"还差…少吃…"提示由其第 3.1 节取代
- 拆成两个 PR：**A** 缺口与减重进度（含算法说明页），**B** 健康习惯分与训练负荷比

## 目标
1. 把每周减重目标分解成**每天的热量缺口目标**，饮食和运动都能完成它；每天独立，不受前一天影响
2. 直观看到"离目标体重还有多少天"，并且每天都有反馈（努力了，天数就减少）
3. 用一个**每周健康习惯分**评价睡眠和锻炼，锻炼部分和"建议负荷"形成闭环
4. 所有算法有一份给人看的说明，网页里能查看

## 非目标
- 恢复分拆解展示（用户决定不做，保持页面简洁；计算方式写在算法说明里）
- 午睡识别（等家人的 Instinct 3 数据到了再评估）
- 拍照识别卡路里（另写规格）
- 跨天结转缺口（每天独立）

## 已决定的问题（2026-11-22 用户确认）
- 今日页四个环的第四个"热量"改成"缺口"
- 今日页卡片顺序与环一致：恢复详情 → 负荷 → 睡眠 → **减重进度** → **今日缺口**（后两张放在最下面，取代原"今日热量"卡片）
- 运动消耗**吃回比例**默认 50%，用户在"我的 → 减重目标"里可改（0 / 25 / 50 / 75 / 100%）
- 锻炼评分 = 负荷达标（闭环）30 分 + 运动量底线 20 分
- 训练负荷比只做提醒，不计入分数

---

## PR A：每日缺口与减重进度

### A1. 名词与公式（metrics/energy.py 纯函数）
| 名称 | 公式 |
|---|---|
| 目标缺口 D | 每周减重目标 × 7700 ÷ 7（0.5 kg/周 → 550） |
| 平时消耗 B | 过去 14 天 Garmin 全天消耗的平均（已有） |
| 平时运动消耗 Ē | 过去 14 天每天运动记录（activity.kcal）合计的平均 |
| 今天运动消耗 E | 今天运动记录的 kcal 合计 |
| 额外运动 X | max(0, E − Ē) |
| **建议摄入** | round(k × B − D + 吃回比例 × X)，再按安全下限（女 1200 / 其他 1500）兜底 |
| 预计全天消耗 P | 今天：max(截至目前的消耗, k × (B − Ē) + E)；过去的日子：k × 当天全天消耗 |
| **今日缺口** | P − 已吃（正数 = 有缺口） |
| 还差 | max(0, D − 今日缺口) |

- k 是已有的体重校准系数（0.8–1.2）
- "还差"的两种完成方式：**少吃 还差 kcal**，或 **多走 还差 ÷ 每步消耗 步**（每步消耗 = 过去 14 天 active_kcal 合计 ÷ 步数合计；没有数据时用 0.04 kcal/步），并换算成快走分钟数（按 100 步/分钟）
- 吃回比例的含义写进算法说明：额外运动 400 kcal、比例 50% → 今天可多吃 200

### A2. 预计达成天数
- 剩余 = 今天的趋势体重（EMA，已有） − 目标体重；≤ 0 时显示"已达成目标"
- 平均缺口 = 最近 30 天里**记录完整**的日子的 (k × 全天消耗 − 摄入) 的平均（**不含今天**，今天还没结束）
- 完整的日子 < 7 天 → 不显示天数，显示"记录满 7 天后显示预计时间"
- 平均缺口 ≤ 0 → 显示"按最近节奏体重不会下降"
- **预计天数** = ceil(剩余 × 7700 ÷ 平均缺口)，**预计日期** = 今天 + 天数
- **比昨天** = 昨天算出的天数 − 今天的天数（正数显示"↓N 天"，负数"↑N 天"，0 显示"持平"）
- **30 天走势**：最近 30 天每天按同样方法算出的预计天数（迷你折线）

### A3. 界面
- 今日页第四个环（2026-11-22 冒烟后用户改定）：环 = **已吃 ÷ 今日可吃额度**，额度 = 建议摄入（已含吃回）。
  中间显示"还可吃 X"（吃超了显示"超出 X"并变红），下方仍叫"缺口"。
  原因：按"缺口 = 预计消耗 − 已吃"画环时，早上还没吃东西环就是满的，不直观
- 缺口卡片：今天已达标但还有额度时显示"已达标，还可以再吃 X kcal"；额度用完后显示"今日缺口目标已完成"
- 卡片顺序：恢复详情 → 负荷 → 睡眠 → 减重进度 → 今日缺口
- **减重进度卡片**：距目标 X kg 还差 Y kg；按最近节奏约 N 天（M 月 D 日）；比昨天 ↓/↑；30 天迷你折线
- **今日缺口卡片**：已吃 / 预计消耗 / 缺口 a / 目标 D、还差 b；少吃 b kcal 或 多走约 s 步（约 m 分钟）；有额外运动时"今天运动多消耗 X → 可多吃 X×比例"；保留"记录饮食"按钮
- 饮食页顶部显示同样的"还差 b"（或"今日目标已完成"）
- 趋势页新增图表"预计达成天数"
- "我的 → 减重目标"新增"运动消耗吃回比例"
- 没设目标体重时：不显示减重进度卡片；缺口环和缺口卡片照常（只需要每周减重速度）

### A4. 算法说明
- `docs/algorithms.md`：用大白话 + 例子说明恢复分（含三项权重和例子）、负荷、睡眠需求、建议摄入、缺口、吃回、预计天数、校准 k、（PR B 再补）健康分与负荷比
- 网页"我的 → 算法说明"：同一份内容的网页版（静态页 `static/algorithms.html`，不引入 Markdown 渲染库）；以网页版为准，docs 里的文件指向它

### A5. 数据与接口
- `weight_goal` 新增 `eat_back_pct INTEGER NOT NULL DEFAULT 50`（取值 0/25/50/75/100），旧库自动加列
- GET/PUT `/api/goal` 增加 `eat_back_pct`
- `/api/today` 的 `energy` 增加：`target_deficit`、`deficit_today`、`projected_burn`、`remaining_deficit`、`extra_exercise_kcal`、`eat_back_kcal`、`steps_equiv`、`walk_minutes`
- `/api/today` 新增 `weight_progress`：`{target_kg, trend_kg, remaining_kg, avg_deficit, days, eta, delta_vs_yesterday, history: [{day, days}]}`；不满足条件时 `days` 为 null 并给 `reason`（`no_goal` / `goal_reached` / `insufficient_days` / `not_losing`）
- `/api/trends?metric=eta` 新增（每天的预计天数）

### PR A 实现约定（2026-11-22，Lead 补充，测试依赖这些接口）
`garmin_recovery/metrics/energy.py`（纯函数）：
```python
def target_deficit(weekly_rate_kg: float) -> float  # 每周目标 × 7700 ÷ 7
def suggested_intake(avg_burn: float, k: float, weekly_rate_kg: float, sex: str | None, *,
                     extra_exercise_kcal: float = 0.0, eat_back_pct: int = 0) -> tuple[int, bool]
    # 原有函数加两个关键字参数（默认值保持旧行为）：round(k×B − D + 比例×X)，再按安全下限兜底
def projected_burn(burn_so_far: float | None, avg_burn: float, avg_exercise: float,
                   exercise_today: float, k: float) -> float
    # 今天用：max(burn_so_far 或 0, k × (avg_burn − avg_exercise) + exercise_today)
def walk_equivalent(kcal: float, kcal_per_step: float | None) -> tuple[int, int]
    # (步数, 分钟)：步数 = ceil(kcal ÷ 每步消耗)，每步消耗为 None 或 ≤ 0 时用 0.04；分钟 = ceil(步数 ÷ 100)
def eta_days(trend_kg: float | None, target_kg: float | None, avg_deficit: float | None,
             complete_days: int) -> tuple[int | None, str | None]
    # 判断顺序：没有目标或趋势 → (None, "no_goal")；剩余 ≤ 0 → (0, "goal_reached")；
    # 完整日 < 7 → (None, "insufficient_days")；平均缺口 ≤ 0 → (None, "not_losing")；否则 (ceil(剩余×7700÷平均缺口), None)
```
`garmin_recovery/report/energy.py`：
- `EnergyDay` 增加字段 `target_deficit, deficit_today, projected_burn, remaining_deficit, extra_exercise_kcal, eat_back_kcal, steps_equiv, walk_minutes`（`deficit_today` = 预计消耗 − 已吃，正数为缺口）；
  原有字段含义不变。过去的日子 `projected_burn` = k × 当天全天消耗（没有消耗数据时 None，相关字段 None）
- 运动消耗 = `activity` 表按账号本地日期汇总的 `kcal`（None 当 0）；平时运动消耗 Ē = 过去 14 天（不含当天）每天合计的平均，没有消耗数据的日子不计入
- 每步消耗 = 过去 14 天 `daily_stats.active_kcal` 合计 ÷ `steps` 合计（不含当天；任一为空的日子跳过；步数合计为 0 时 None）
- `weight_progress(store, account_id, today: date) -> dict`：`{target_kg, trend_kg, remaining_kg, avg_deficit, complete_days, days, eta, delta_vs_yesterday, reason, history}`
  - 平均缺口按"今天之前 30 天"里记录完整且有消耗数据的日子计算：k × 全天消耗 − 摄入（k 用当天的校准系数）
  - `eta` = today + days（ISO 日期），days 为 None 时 None；`delta_vs_yesterday` = 昨天（以昨天为 today 计算）的 days − 今天的 days，任一为 None 时 None
  - `history`：最近 30 天（含今天）每天的 `{day, days}`
- `eta_trend(store, account_id, start, end) -> dict`：`{points: [{day, value}]}`，value 为当天的预计天数
`garmin_recovery/nutrition/store.py`：`get_goal` 返回增加 `eat_back_pct`（默认 50）；`set_goal(account_id, target_kg, weekly_rate_kg, eat_back_pct: int | None = None)`，None 表示不修改（新建时 50）
API：PUT `/api/goal` 可选 `eat_back_pct`（0/25/50/75/100，其他 422；省略不修改）；`/api/today` 增加 `weight_progress`；`/api/trends?metric=eta`

### PR A 规格缺口决议（2026-11-22，Tester 提出，Lead 决定）
1. **吃回对所有日子都生效**（过去的日子按当天的运动计算，回看昨天时看到的就是昨天允许吃的量）。
   因此 `test_nutrition_store.py` 里两个按旧公式断言 `suggested_kcal` 的测试需要 Tester 更新（例如把该测试的吃回比例设为 0，或按新公式改期望值）
2. `energy_day(store, account_id, day, *, today: date | None = None)`：`day == today` 时按"今天"计算预计消耗；`today` 为 None 时当作过去的日子。API 传入账号时区的今天
3. 确认：`extra_exercise_kcal` = X，`eat_back_kcal` = 比例 ÷ 100 × X
4. 确认：过去的日子没有消耗数据时，`steps_equiv`、`walk_minutes` 也为 None
5. 今天没有 14 天消耗历史时：`suggested_kcal` 为 None（同现状），`target_deficit` 照常；平时运动消耗 Ē 无法计算 → `extra_exercise_kcal`、`eat_back_kcal` 为 None；
   `projected_burn` = 截至目前的消耗（也没有时 None）；`deficit_today`、`remaining_deficit`、`steps_equiv`、`walk_minutes` 依此计算，`projected_burn` 为 None 时都为 None
6. 确认：`goal_reached` 时 `days` = 0，`eta` = 今天
7. 确认：`/api/trends?metric=eta` 返回 `{metric, days, points: [{day, value}]}`，`days` 的取值与其他指标一致；不返回 summary
8. `PUT /api/goal` 的 `eat_back_pct` 显式传 null → 422
9. 算法说明页的地址是 `/algorithms.html`（与首页同级，由路由返回静态文件）
10. 确认：`no_goal` 时 `history` 仍有 30 项，`days` 都为 None
11. 确认：平均缺口按当天记录的摄入合计；"没记全"的日子和没有消耗数据的日子都不算完整
12. `walk_equivalent` 的 kcal ≤ 0 时返回 (0, 0)

### PR A 验收标准
- [ ] 公式：给定 B、Ē、E、k、D、比例 → 建议摄入、预计消耗、今日缺口、还差与手算一致；安全下限仍生效
- [ ] 吃回比例 0 / 50 / 100 分别得到 0 / X/2 / X 的加成；只接受 5 个取值，其他 422
- [ ] 今天：截至目前的消耗大于估算时用实际值；过去的日子用全天消耗
- [ ] 预计天数：完整日 < 7 → insufficient_days；平均缺口 ≤ 0 → not_losing；剩余 ≤ 0 → goal_reached；不含今天
- [ ] 比昨天：昨天与今天的天数差，符号正确
- [ ] 每步消耗没有数据时用 0.04
- [ ] 多账号隔离：所有新字段只用本人数据
- [ ] 旧库升级后 eat_back_pct = 50
- [ ] 界面（Playwright 冒烟）：第四个环是"缺口"；卡片顺序正确；未设目标体重时没有减重进度卡片；"我的"能修改吃回比例；算法说明页能打开

---

## PR B：健康习惯分与训练负荷比

### B1. 每周健康习惯分（0–100，metrics 新模块纯函数）
按"最近 7 个完整的日子"（不含今天）滚动计算；趋势页按自然周（周一至周日）显示。

**睡眠 50 分**
- 睡够了（30）：30 × 平均(min(1, 当晚睡眠 ÷ 当晚睡眠需求))
- 规律（20）：入睡时间（按当地时间，跨午夜处理）的标准差 ≤ 30 分钟满分，≥ 90 分钟 0 分，中间线性

**锻炼 50 分**
- 负荷达标（30）：每天一个达标分，取平均 × 30；没有建议区间（没有恢复分）的日子不计入
  - 在建议区间 [低, 高] 内：1
  - 低于下限：max(0, 负荷 ÷ 低)
  - 高于上限：max(0.5, 1 − (负荷 − 高) ÷ 6)（练多了有风险，但扣得比偷懒少）
- 运动量底线（20）：20 × min(1, 等效分钟 ÷ 150)；等效分钟 = 运动记录里心率 2–3 区的分钟 + 2 × 4–5 区的分钟（WHO：1 分钟高强度 ≈ 2 分钟中等强度）

**数据不足**：7 天里有睡眠数据的 < 4 天 → 睡眠部分为 null；有负荷的 < 4 天 → 锻炼部分为 null；任一部分为 null 时总分为 null，只显示另一部分

### B2. 训练负荷比
- 负荷比 = 最近 7 天平均负荷 ÷ 最近 28 天平均负荷（不含今天；28 天中有负荷的 < 14 天时为 null）
- > 1.5 时，今日页负荷卡片显示提醒"最近 7 天加量较猛（负荷比 1.6），注意恢复"；其他情况不显示

### B3. 界面
- 趋势页新增图表"健康分"：按周柱状，点按显示睡眠 / 锻炼两部分得分和四个小项
- "我的"页不加内容；今日页只增加负荷比提醒（仅 > 1.5 时）
- 算法说明补充健康分和负荷比

### B4. 接口
- `/api/trends?metric=health`：`[{week_start, total, sleep, exercise, parts: {sleep_enough, sleep_regular, strain_fit, volume}}]`
- `/api/today` 的 `strain` 增加 `load_ratio`（可为 null）

### PR B 实现约定（2026-11-23，Lead 补充，测试依赖这些接口）
`garmin_recovery/metrics/health.py`（纯函数，docstring 写公式）：
```python
def sleep_enough_score(slept_hours: Sequence[float | None], need_hours: Sequence[float | None]) -> float | None
    # 30 × 平均(min(1, 睡眠 ÷ 需求))，只取两者都有值的晚上；这样的晚上 < 4 → None
def sleep_regular_score(onset_minutes: Sequence[float | None]) -> float | None
    # 入睡时间用"距当地 12:00 的分钟数"（23:00 → 660，次日 01:00 → 780，避免跨午夜）
    # 总体标准差 ≤ 30 → 20 分，≥ 90 → 0 分，中间线性；有值 < 4 → None
def strain_fit(strain: float | None, target: tuple[float, float] | None) -> float | None
    # 任一为 None → None；区间内 1；低于下限 max(0, 负荷 ÷ 低)；高于上限 max(0.5, 1 − (负荷 − 高) ÷ 6)
def strain_fit_score(fits: Sequence[float | None]) -> float | None   # 30 × 平均（忽略 None）；有值 < 1 → None
def equivalent_minutes(zone_seconds: Mapping[int, float]) -> float  # (2、3 区秒数 + 2 × 4、5 区秒数) ÷ 60
def volume_score(equiv_minutes: float) -> float                     # 20 × min(1, 分钟 ÷ 150)
def health_score(sleep_enough: float | None, sleep_regular: float | None,
                 strain_fit: float | None, volume: float | None) -> dict
    # {total, sleep, exercise, parts: {sleep_enough, sleep_regular, strain_fit, volume}}
    # sleep = 两项之和（任一 None → None）；exercise 同理；total = 两部分之和（任一 None → None）；数值保留 1 位小数
def load_ratio(last7: Sequence[float | None], last28: Sequence[float | None]) -> float | None
    # 7 天平均 ÷ 28 天平均（都忽略 None）；28 天有值 < 14、7 天没有值、28 天平均为 0 → None；保留 2 位小数
```
`garmin_recovery/report/health.py`：
- `week_health(store, account_id, days: Sequence[date], *, base_sleep_hours=7.5) -> dict`：对给定的日子算 `health_score`，另加 `days_with_sleep`、`days_with_strain`
  - 某天 d 的睡眠 = d 的 `daily_sleep.total_s`；需求 = 以 d−1 为"今天"算的睡眠需求（与 daily_summary 里睡眠表现用的相同）；入睡 = `start_utc` 换成账号时区
  - 某天 d 的负荷与建议区间 = daily_summary(d) 的 `strain.score` 和 `strain_target`
  - 运动量 = 这些日子里（按 activity.day）所有运动的 `activity_hr_zone` 秒数
  - 数据不足：有睡眠的日子 < 4 → 睡眠两项 None；有负荷的日子 < 4 → 锻炼两项 None
- `health_trend(store, account_id, start: date, end: date, today: date, *, base_sleep_hours=7.5) -> dict`：
  `{points: [{week_start, total, sleep, exercise, parts}]}`，按自然周（周一开始），包含 start 所在的周到 end 所在的周；每周只用 < today 的日子
- `load_ratio_for(store, account_id, today: date) -> float | None`：today 之前 7 天 / 28 天的负荷
- API：`/api/trends?metric=health&days=7|30|90`（`{metric, days, points}`）；`/api/today` 的 `strain` 增加 `load_ratio`
- 界面：趋势页图表"健康分"（按周柱状，点按显示两部分和四小项）；今日页负荷卡片在 `load_ratio > 1.5` 时显示提醒

### PR B 规格缺口决议（2026-11-23，Tester 提出，Lead 决定）
1. 四个小项各自 round(x, 1)；sleep / exercise / total 用**未取整**的小项求和后再 round(x, 1)
2. 确认：负荷为 0 的日子算"有负荷"（计入 days_with_strain 和负荷比）
3. 确认：有负荷但没有建议区间的日子计入 days_with_strain，不计入 strain_fit；全都没有建议区间时 strain_fit 为 None，锻炼部分为 None
4. 确认：锻炼部分有效但没有运动记录时，运动量 = 0
5. 确认：只统计 2–5 区，1 区不计入
6. health_trend：start 所在周到 end 所在周，每周用周一到周日中 **< today** 的日子（start 之前、end 之后但同一周内的日子也计入）；完全在今天之后的周照样返回，各值为 None
7. 确认：`/api/trends?metric=health` 按 start = 今天 − (days − 1)、end = 今天（账号时区），使用用户设置的 base_sleep_hours；week_start 为 ISO 日期字符串
8. `/api/today?date=X` 的 `load_ratio` = `load_ratio_for(X)`（与其他字段一致，看的是那一天）
9. 确认：入睡分钟 = (时 × 60 + 分 − 720) mod 1440

### PR B 验收标准
- [ ] 四个小项各自的公式与边界（满分、0 分、线性中间值、跨午夜入睡时间）
- [ ] 负荷达标：区间内 1、低于下限按比例、高于上限最低 0.5、没有建议区间的日子不计入
- [ ] 等效分钟：4–5 区按 2 倍
- [ ] 数据不足时的 null 规则
- [ ] 负荷比：> 1.5 才提醒；数据不足为 null
- [ ] 多账号隔离
- [ ] 界面（Playwright 冒烟）：趋势页有"健康分"图表；负荷比提醒只在 > 1.5 时出现

## 开放问题
（无）
