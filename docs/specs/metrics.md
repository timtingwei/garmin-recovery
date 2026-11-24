# 规格：恢复分、负荷、睡眠需求（metrics）

- 状态：已完成（2026-11-21，PR #7）
- 分支：feat/metrics
- 依赖：ingest-garmin（已合并）
- 相关：ADR-001（分层：metrics 是纯函数）

## 目标
用 Garmin 的原始数据算出今日页 4 个环中的 3 个：**恢复分（0–100%）、负荷（0–21）、睡眠分与睡眠需求**；
第 4 个环（热量）在 nutrition-weight 规格里。所有指标对**每个人自己的历史基线**计算，不和别人比。

## 非目标
- 不做医学诊断，不做训练计划
- 不用机器学习；权重先用固定值，以后可以用"主观感受打卡"校准（另写规格）
- 不在数据库里缓存计算结果（数据量小，按需计算；需要时再加缓存）

## 算法

### 1. 个人基线
- 窗口：**当天之前**的 30 天（不含当天），只取有值的天
- 有效天数 < 14 时，基线为"建立中"，依赖它的指标返回 None，并附带原因 `baseline_building`
- HRV 先取自然对数再算均值和标准差（HRV 分布右偏，对数化是运动科学文献的常规做法）
- 标准差下限：ln(HRV) 为 0.05，静息心率为 1.0 bpm（防止基线太稳定时一点波动就被放大）

### 2. 恢复分
```
z_hrv   = (ln(今日HRV) − 基线均值) / 基线标准差
z_rhr   = (今日静息心率 − 基线均值) / 基线标准差
睡眠项 s = clamp((睡眠表现 − 0.85) / 0.10, −2, 1.5)      # 睡眠表现见第 4 节；无睡眠数据时 s = 0
综合    = 0.60 × z_hrv − 0.25 × z_rhr + 0.15 × s
恢复分  = round(100 × Φ(综合))，再限制在 1–99            # Φ = 标准正态累积分布函数
```
- 分档：**绿 67–99、黄 34–66、红 1–33**
- 今日没有 HRV 时，恢复分为 None，原因 `no_hrv`（不用其他数据凑一个分数）
- 今日没有静息心率时，z_rhr 取 0
- **呼吸频率提醒**（不影响分数）：今日睡眠平均呼吸频率比 30 天均值高 ≥ 1.0 次/分时，附带提醒 `resp_elevated`
- 输出同时包含 z_hrv、z_rhr、s 和基线范围，用于详情卡片的"低于基线 / 比平时高"
- 基线范围的显示值：HRV 为 exp(均值 ± 1 标准差)，静息心率为 均值 ± 1 标准差

### 3. 负荷（0–21）
基于 Banister TRIMP（训练冲量），只用全天心率 hr_sample：
```
心率储备比 HRr = clamp((心率 − 静息心率) / (最大心率 − 静息心率), 0, 1)
每个采样点 i 的时长 Δt_i = 到下一个采样点的分钟数，上限 5 分钟（间隔更长说明没戴表）
TRIMP = Σ  Δt_i × HRr_i × a × e^(b × HRr_i)      只累加 HRr_i ≥ 0.40 的点（过滤日常走动的噪声；ADR-006）
        男 a=0.64 b=1.92；女 a=0.86 b=1.67；性别未知按男
负荷  = round(21 × ln(1 + TRIMP) / ln(1 + TRIMP_REF), 1)，上限 21
TRIMP_REF = 1900（ADR-006 用真实数据校准；初始值为 1500）
```
- "当天"= 账号时区的 0:00–24:00
- **当天没有任何心率采样点**（没戴表或还没同步）时，负荷为 None，原因 `no_hr_samples`，
  不当成 0；有采样点但全部低于阈值时，负荷才是 0
- **静息心率**：当天 daily_stats.resting_hr，缺失时用 30 天基线均值，都没有则负荷为 None（原因 `no_resting_hr`）
- **最大心率**按优先级：profile.max_hr（以后用户可在"我的"里设置）→ 过去 365 天 activity.max_hr 的最大值 → 208 − 0.7 × 年龄（Tanaka 公式）
  → 都没有时负荷为 None（原因 `no_max_hr`）
- **拆分**：同时输出运动时段内的负荷贡献（采样点落在某条运动 [start, start+duration] 内的部分），
  用于今日页"日常活动 x · 运动 y"和每条运动的"+负荷"。拆分时各部分的 TRIMP 分别换算：
  运动贡献 = 总负荷 × 运动 TRIMP / 总 TRIMP；**总 TRIMP 为 0 时，各运动贡献和日常部分都为 0**
- **建议负荷区间**（按当天恢复分）：绿 14–18、黄 10–14、红 5–10；恢复分为 None 时不给建议
- TRIMP_REF 和阈值已按 ADR-006 用真实数据校准（初始值 1500 / 0.20）。家人数据接入后再检查分布，需要调整时新写 ADR

### 4. 睡眠
- **睡眠分**：直接用 Garmin 的 daily_sleep.score（不自己算）
- **睡眠需求**（今晚需要睡多久）：
```
基础需求 = 用户设置，默认 7.5 小时
负荷加成 = max(0, (今日负荷 − 10) / 11) × 0.75 小时        # 负荷 21 时最多 +45 分钟
睡眠债   = 过去 3 晚 Σ max(0, 当晚需求 − 实际睡眠)，只计入 1/3，上限 1 小时
需求     = 基础需求 + 负荷加成 + 睡眠债
```
  "当晚需求"递归太复杂，第一版用基础需求代替
- **睡眠表现** = 昨晚实际睡眠 / 昨晚的睡眠需求（用前一天的负荷和睡眠债算），上限 1.0；用于恢复分的睡眠项
- 今日页显示的"需要 7h50"是**今晚**的睡眠需求

## Python 接口（测试只依赖这些）
```python
# garmin_recovery/metrics/baseline.py（纯函数）
@dataclass(frozen=True)
class Baseline: mean: float; sd: float; n: int        # 已应用标准差下限
def baseline(values: Sequence[float | None], *, log: bool = False, sd_floor: float,
             min_days: int = 14) -> Baseline | None

# garmin_recovery/metrics/recovery.py（纯函数）
@dataclass(frozen=True)
class Recovery:
    score: int | None; zone: Literal["green", "yellow", "red"] | None
    reason: str | None                                   # baseline_building / no_hrv
    z_hrv: float | None; z_rhr: float | None; sleep_term: float
    hrv_range: tuple[float, float] | None; rhr_range: tuple[float, float] | None
    alerts: tuple[str, ...]                              # ("resp_elevated",)
def recovery(hrv: float | None, rhr: float | None, sleep_performance: float | None,
             resp: float | None, hrv_history: Sequence[float | None],
             rhr_history: Sequence[float | None], resp_history: Sequence[float | None]) -> Recovery
def strain_target(recovery_score: int | None) -> tuple[float, float] | None

# garmin_recovery/metrics/strain.py（纯函数）
@dataclass(frozen=True)
class Strain:
    score: float | None; trimp: float; reason: str | None   # no_hr_samples / no_resting_hr / no_max_hr
    activity_scores: dict[str, float]                    # 运动 ID -> 该运动贡献的负荷
    other_score: float | None                            # 日常活动部分
def max_hr(profile_max: int | None, activity_maxes: Sequence[int | None],
           birth_year: int | None, today: date) -> int | None
def strain(samples: Sequence[tuple[datetime, int]], resting_hr: float | None,
           max_hr: int | None, sex: str | None,
           activities: Sequence[tuple[str, datetime, float]]) -> Strain   # (ID, 开始, 时长秒)

# garmin_recovery/metrics/sleep.py（纯函数）
def sleep_need_hours(base_hours: float, strain_today: float | None,
                     last_nights_hours: Sequence[float | None]) -> float
def sleep_performance(actual_hours: float | None, need_hours: float) -> float | None

# garmin_recovery/report/daily.py（读 Store，组装当天全部指标；不是纯函数）
def daily_summary(store: Store, account_id: int, day: date, *, base_sleep_hours: float = 7.5) -> DailySummary
def series(store: Store, account_id: int, metric: str, start: date, end: date) -> list[tuple[date, float | None]]
    # metric ∈ recovery / hrv / rhr / sleep_hours / sleep_score / strain
```
`DailySummary` 字段：day、recovery（Recovery）、strain（Strain）、strain_target、sleep_score、sleep_hours、
sleep_need_hours（今晚）、sleep_stages（深/浅/REM/清醒秒数）、sleep_start_utc / sleep_end_utc、
activities（当天运动列表，含各自负荷贡献）、burn_kcal（daily_stats.total_kcal）。

### 规格缺口决议（2026-11-21，Tester 提出，Lead 决定）
1. 性别取 profile.sex 的 Garmin 原始值，不区分大小写：`FEMALE` 用女性系数，其他（`MALE`、None、未知）用男性系数
2. strain() 内部先按时间排序；每个点的 Δt = 到**当天**下一个点的分钟数（上限 5）；当天最后一个点 Δt = 0，不用第二天的点
3. 基线标准差用样本标准差（ddof = 1）
4. recovery() 使用传入的全部历史（调用方负责传"当天之前 30 天"），与顺序无关
5. 只有静息心率基线不足 14 天时，不影响恢复分，z_rhr = 0；只有 HRV 基线不足时才返回 baseline_building
6. 原因优先级：恢复分 no_hrv > baseline_building；负荷 no_hr_samples > no_resting_hr > no_max_hr
7. 呼吸频率基线同样需要 ≥ 14 天，不足或历史为空时不给提醒
8. 年龄 = 当天年份 − 出生年份；Tanaka 结果四舍五入为整数（half-up：x.5 进位，用 floor(x + 0.5)）。
   恢复分 round(100·Φ) 和负荷 round(…, 1) 使用 Python 的 round（.5 时取偶数）；它们由浮点运算得出，几乎不会恰好落在 .5，影响可以忽略
9. "过去 365 天"= [当天 − 364, 当天]，包含当天
10. sleep_need_hours：strain_today 为 None 时没有加成；last_nights_hours 中的 None 忽略（不当成欠睡）；按传入的晚数计算
11. 睡眠的"晚"用 daily_sleep.day（醒来那天）表示：
    - 今晚需求：负荷用当天负荷，最近 3 晚 = day、day−1、day−2 的睡眠
    - 昨晚需求（用于睡眠表现）：负荷用前一天的负荷，最近 3 晚 = day−1、day−2、day−3 的睡眠
12. 负荷为 None 时：trimp = 0、activity_scores = {}、other_score = None。activity_scores 包含贡献为 0 的运动，保留 1 位小数；
    other_score = round(总负荷 − Σ 运动贡献, 1)
13. 运动时段为半开区间 [开始, 开始 + 时长)；落在多条运动重叠部分的点，只归属开始时间最早的那条
14. DailySummary 是 dataclass；sleep_stages 是 dict，键为 deep / light / rem / awake（秒）；sleep_start_utc / sleep_end_utc 为字符串；
    activities 是 `ActivitySummary(id, type, start_utc, duration_s, avg_hr, max_hr, kcal, strain)` 的列表，strain 为该运动的负荷贡献
15. series：hrv = daily_hrv.last_night_avg，rhr = daily_stats.resting_hr，sleep_hours = daily_sleep.total_s / 3600，
    sleep_score = daily_sleep.score，recovery / strain 与 daily_summary 相同；metric 不合法时抛 ValueError
16. daily_summary / series 遇到不存在的账号时抛 ValueError
17. sleep_need_hours 的 docstring 说明这是本项目自定的启发式规则（没有对应文献）

### 审查修复第 1 轮（2026-11-21，Codex 在 PR #7 提出，Lead 决定）
1. **跨午夜的运动**：计算某天负荷的拆分时，使用与该天（账号时区 0:00–24:00）**有时间重叠**的所有运动，
   而不只是 activity.day 等于该天的运动。例如 23:30–01:30 的运动，在第二天 00:00–01:30 的采样点也计入这条运动。
   daily_summary.activities 仍然只列出当天开始的运动；跨午夜运动在第二天的贡献只体现在 strain.activity_scores 里
2. （Tester 提出的缺口，Lead 决定）`ActivitySummary.strain` 是这条运动在**开始那天**的负荷贡献（不含跨到第二天的部分），
   界面上标注为"当天负荷贡献"；持续超过 24 小时的运动按同样规则计入它覆盖的每一天

## 验收标准
- [ ] 基线：有效天数 13 天返回 None，14 天返回值；None 值被忽略；不包含当天
- [ ] 基线：标准差低于下限时使用下限
- [ ] 恢复分：今日 HRV = exp(ln HRV 基线均值)（即 ln(今日 HRV) 等于基线均值）、静息心率等于其基线均值、睡眠表现 0.85 时，恢复分 = 50。
      例：过去 30 天 HRV 全为 50 ms、静息心率全为 52 时，今日 HRV 50 ms、静息心率 52 → 50 分
- [ ] 恢复分：HRV 越高分数越高，静息心率越高分数越低，睡眠越好分数越高（单调性）
- [ ] 恢复分：结果始终在 1–99；分档边界 33/34、66/67 正确
- [ ] 恢复分：今日无 HRV → None + no_hrv；基线不足 → None + baseline_building；无静息心率时 z_rhr = 0
- [ ] 呼吸频率比均值高 ≥ 1.0 时附带 resp_elevated，且不改变分数
- [ ] 负荷：没有任何采样点 → None + no_hr_samples；有采样点但全部低于阈值 → 0（两种情况分别验收）
- [ ] 负荷：单调性（心率越高、时间越长，负荷越高）；上限 21
- [ ] 负荷：采样间隔超过 5 分钟按 5 分钟计；心率低于静息心率时 HRr = 0
- [ ] 负荷：男女系数不同；性别未知按男
- [ ] 负荷：运动贡献之和 + 日常部分 = 总负荷（误差 ≤ 0.1）；总 TRIMP 为 0 但当天有运动时，各运动贡献和日常部分都为 0
- [ ] 最大心率：按 profile → 运动最大值 → Tanaka 的优先级；都没有 → 负荷 None + no_max_hr
- [ ] 负荷："当天"按账号时区划分（UTC 16:00 前后的采样点分属上海时区的两天）
- [ ] 建议负荷区间：三档边界正确；恢复分为 None 时返回 None
- [ ] 睡眠需求：负荷 ≤ 10 时没有加成；负荷 21 时加成 0.75 小时；睡眠债上限 1 小时
- [ ] 睡眠表现：上限 1.0；无睡眠数据时为 None
- [ ] daily_summary：用 fixture 数据库组装结果，各字段与单独调用纯函数的结果一致；只读该账号的数据
- [ ] series：返回 [start, end] 每天一项，没有数据的天为 None
- [ ] 所有 metrics/ 下的函数不访问数据库和网络（测试时不提供 Store 也能调用）
- [ ] 每个公式在 docstring 里写明公式和参考来源（AGENTS.md 编码约定）

## 参考
- Plews DJ et al. (2013). Training adaptation and heart rate variability in elite endurance athletes. *Int J Sports Physiol Perform*.（ln rMSSD 与滚动基线）
- Banister EW (1991). Modeling elite athletic performance.（TRIMP）
- Tanaka H et al. (2001). Age-predicted maximal heart rate revisited. *JACC*.（208 − 0.7 × 年龄）

## 已决定的问题（2026-11-21 用户确认）
1. 基础睡眠需求默认 7.5 小时，以后可以在"我的"里设置
2. 恢复分权重先用初始值；"主观感受打卡"校准以后另写规格
