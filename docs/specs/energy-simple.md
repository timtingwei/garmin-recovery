# 规格：简化消耗与预计达成（手表管今天、体重秤管趋势、每周校正）（energy-simple）

- 状态：已审核（2026-12-25，开放问题全部按建议）
- 分支：feat/energy-simple（后端）；界面并入 deficit-unify PR B（#60，分支 feat/deficit-unify-ui）
- 依赖：deficit-unify PR A（#61）先合并。本规格只替换消耗来源、校正系数和预计达成，锁定、待确认、统一缺口、额度公式都沿用 deficit-unify
- 来源：2026-12-25 用户决定。以下只记结论，不记具体数值
  - 现在的算法层层叠加修正：公式基础代谢、完整度、校准系数、连续记全规则。用户自己核对不了，做成产品后新用户也看不懂
  - 家人账号冒烟（PR 61）发现：按公式基础代谢算出的缺口远小于体重的实际变化，按手表全天消耗算更接近实际；校准系数因为「连续 14 天记全」从未启用
  - 本 app 为家人服务；算法取舍以家人账号为准，用户本人的账号饮食记录不全，不作依据
- 推翻的旧决定：
  - deficit-streak（2026-12-19）的「消耗改用公式基础代谢」
  - deficit-unify（2026-12-25）的「基础代谢保持公式值」
  - weight-fix 6.1 的「预计达成按加权平均缺口」
- 取代：
  - deficit-streak.md 0.2、0.3 里公式基础代谢的部分（完整度 f 只保留为内部的同步判断，见 0.2）
  - weight-fix.md 5（基础代谢口径差异提示）、6.1（加权平均缺口）
  - deficit-unify.md 中出现 k 的公式（k 一律换成本规格的 c），4.1 的 explain 结构，4.4
  - 合并后在这三份规格里各加一行取代说明

## 目标
做成产品时，新用户第一天就能用，每个数字都能用一句话讲清楚：
1. **今天还能吃多少** = 手表的全天消耗 × 校正系数 − 目标缺口
2. **还要多少天** = 剩余体重 ÷ 最近 4 周体重的下降速度。称重不够时，按计划速度算，并且标明是按计划
3. **手表准不准**：每周一，用最近 4 周的记录和体重变化校正一次手表的消耗，并用一句话告诉用户手表估高了还是估低了

## 非目标
- 不改锁定、待确认、统一缺口的定义、额度公式的结构（deficit-unify 1.2、2、3）
- 不改趋势线 EMA（weight-fix 2）、7700 kcal/kg、安全下限
- 不做个性化的基础代谢输入，不读 Garmin 以外的数据源

## 0. 手表消耗 W
### 0.1 过去的日子
```
W = Garmin active_kcal + Garmin bmr_kcal   （当天的原值）
```
不再用公式基础代谢，也不再乘完整度。

### 0.2 数据有没有同步完（内部判断，界面上不出现这个概念）
- b_ref = 当天之前 14 天里步数不为空的日子的 Garmin bmr 中位数（沿用 deficit-streak 0.3）
- 过去的日子：步数为空、active 或 bmr 为空、或 Garmin bmr < 0.9 × b_ref → W = None（没同步完，按 deficit-unify 3.2 判 pending 或跳过）

### 0.3 今天（预计）
沿用 deficit-unify 1.1，基础代谢 M 换成 b_ref：
```
f = min(1, 今天 Garmin bmr ÷ b_ref)
a = max(0, 今天 active_kcal − E)          （已发生的非运动活动）
Ā = 过去 14 天有 W 的日子 max(0, active_kcal − E) 的平均
Ŵ = b_ref + a + (1 − f) × Ā + E
```
b_ref 为 None（没有历史数据）时用今天的 Garmin bmr ÷ f 估全天，f 也为 None → Ŵ = None。
今天步数为空 → Ŵ = b_ref + Ā + E。

## 1. 校正系数 c（每周一更新）
### 1.1 什么时候算、用哪段数据
- 计算日 = 账号时区本周的周一。本周内每一天都用同一个 c（额度不会天天变）
- 开始日 = 第一条饮食记录的日期
- 窗口 = [max(计算日 − 28, 开始日 + 14), 计算日 − 1]，跳过开始后头 14 天的水分期
- 称重：窗口内每天选用的称重（规则同 weight-fix），**排除可疑称重**（weight-fix 3：和前一天趋势相差 ≥ 2 kg）

### 1.2 启用条件（三条都满足）
- 窗口内记全的日子 ≥ 14 天（记全 = 有饮食记录、没标「没记全」；不要求连续）
- 窗口内有效称重 ≥ 4 次
- 首末有效称重相隔 ≥ 14 天

不满足时 c = 1，并返回原因和进度（见 4.2）。

### 1.3 公式
```
平均摄入      Ī = 窗口内记全日子的摄入平均
体重速度      b = 有效称重对日期的最小二乘斜率（kg/天）
实际消耗      T = Ī − b × 7700
手表平均消耗  W̄ = 窗口内 W 不为 None 的日子的 W 平均
c             = clamp(T ÷ W̄, 0.70, 1.30)
```
- 用回归斜率，不用趋势线首末相减：回归不受趋势线的滞后和起点影响
- 没记全的日子不参与 Ī，等于按记全日子的平均摄入估。如果没记的日子其实吃得更多，c 会偏小，结果偏保守
- W̄ 为 None 或 ≤ 0 → c = 1，原因 no_watch_data
- 一句话（界面用）：
  - c < 0.97：「按你最近 4 周吃的和体重变化，手表对你的消耗估高了约 X%，额度已相应调低」
  - c > 1.03：「……估低了约 X%，额度已相应调高」
  - 其余：「手表对你的消耗估得基本准」
  - X = round(|c − 1| × 100)；被 clamp 截断时加一句「（已到调整上限 30%，请检查 Garmin 资料里的体重、身高、年龄）」

### 1.4 用到的地方
- 过去的日子 C = c × W；今天 Ĉ = c × Ŵ
- 缺口、额度、达成：deficit-unify 1.2、2、3 里的 k 一律换成 c（c 取那一天所在那周的值）

## 2. 预计达成（取代加权平均缺口）
### 2.1 实际模式（称重够时）
```
剩余     R = 今天的趋势体重 − 目标
速度     v = 最近 28 天（含今天）有效称重的回归每周速度（kg/周，负数 = 在降）
天数     = ceil(R ÷ (−v ÷ 7))
```
- 条件：最近 28 天内有效称重 ≥ 4 次，并且首末相隔 ≥ 14 天
- v ≥ 0 → 天数 = None，reason = not_losing（界面：「最近 4 周体重没有下降」）
- 今天距开始日 < 42 天时加 note = early（界面：「前几周含较多水分，通常偏快」）

### 2.2 计划模式（称重不够时）
```
天数 = ceil(R ÷ (每周目标减重 ÷ 7))
```
reason = plan（界面：「按计划每周 X kg；称满 2 周、至少 4 次后改按实际」）

### 2.3 其他
- 没有目标 → no_goal；R ≤ 0 → goal_reached（同现在）
- 历史走势（history）、比昨天（delta_vs_yesterday）、趋势页「预计达成」曲线：每一天都按同样的规则算
- 每日反馈（weight-fix 6.2）：fat_g_today 不变；eta_gain_days = round(今天缺口 ÷ (7700 × 每天速度), 1)，每天速度 = −v ÷ 7（实际模式）或 每周目标 ÷ 7（计划模式）；速度 ≤ 0 → None

## 3. 删除
- 消耗里的公式基础代谢（`bmr_mifflin` 不再被调用，函数保留）、`bmr_source` 恒为 garmin
- 加权平均缺口 `weighted_deficit`、`ETA_HALF_LIFE_DAYS`、连续记全 `longest_run`、旧校准 `calibration()`（metrics 函数删除）
- `bmr_gap_pct` 和基础代谢口径差异提示（被 1.3 的「已到调整上限」提示取代）
- `weight_eta_days`、`by_weight`（并入主天数）

## 4. 接口
### 4.1 metrics/energy.py（纯函数，docstring 写公式）
- `correction(intakes: Sequence[float], burns: Sequence[float], weigh_ins: Sequence[tuple[int, float]]) -> tuple[float, str | None, dict]`
  - intakes = 窗口内记全日子的摄入；burns = 窗口内 W 不为 None 的 W；weigh_ins = [(天序号, kg)] 有效称重
  - 返回 (c, 原因, 明细)，原因 ∈ {None, "insufficient_logs", "insufficient_weigh_ins", "insufficient_span", "no_watch_data"}，按这个顺序判断
  - 明细 = {"avg_intake", "intake_days", "rate_kg_per_day", "implied_burn", "avg_watch", "watch_days", "raw_ratio", "clamped": bool}（不可算的项为 None）
- `eta_by_weight(remaining_kg: float | None, weigh_ins: Sequence[tuple[int, float]], plan_rate_kg: float) -> tuple[int | None, str | None, str]`
  - 返回 (天数, 原因, 模式 "actual" | "plan")；原因 ∈ {None, "no_goal", "goal_reached", "not_losing", "plan"}
- 删除 `calibration`、`eta_days`；`projected_burn_today` 的 bmr 参数含义改为 b_ref（签名不变）

### 4.2 report/energy.py
- `EnergyDay.calibration_k` = c，`calibration_reason` = 1.2 的原因；新增 `correction: dict`：
  ```
  {"c", "reason", "week_start", "window_start", "window_end",
   "logged_days", "need_logged": 14, "weigh_ins", "need_weigh_ins": 4, "span_days", "need_span": 14,
   "earliest_window_start": 开始日 + 14,
   "avg_intake", "rate_kg_per_week", "implied_burn", "avg_watch", "raw_ratio", "clamped", "sentence"}
  ```
  sentence 为 1.3 的那句话；不满足条件时为进度句：「再记 X 天饮食、称 Y 次体重后，会用你的实际体重校正手表」（X、Y 为还差的数，≤ 0 的那项不写；只差时间时写「X 月 X 日起开始校正」）
- `burn_breakdown`：今天 `{"kind": "today", "bmr" (= b_ref), "fraction", "active_so_far", "rest_fill", "exercise", "c", "total"}`；过去 `{"kind": "past", "garmin_active", "garmin_bmr", "c", "total"}`（k 字段改名为 c）
- `weight_progress()`：
  ```
  {"target_kg", "trend_kg", "remaining_kg", "days", "eta", "reason", "mode", "note",
   "rate_kg_per_week", "plan_rate_kg", "delta_vs_yesterday", "history",
   "explain": {"mode", "trend_kg", "target_kg", "remaining_kg", "rate_kg_per_week" | "plan_rate_kg",
               "days", "window_start", "window_end",
               "weigh_ins": [{"day", "kg", "used": bool, "suspect": bool}, ...],   // 窗口内全部称重，日期升序
               "need_weigh_ins": 4, "need_span": 14, "span_days"}}
  ```
  删除 avg_deficit、complete_days、latest_kg 以外的旧 explain 字段、weight_eta_days、weight_rate_kg、bmr_gap_pct
- `eta_trend()`：points 的 value 按第 2 节；progress = 以 end 为今天的 weight_progress 的 explain
- 月历、kcal_trend、explain 里的缺口自动跟随（C = c × W）

### 4.3 web
- `/api/today`：energy.correction、burn_breakdown 按 4.2；weight_progress 按 4.2
- 不新增接口

### 4.4 scripts/weight_check.py
改为输出：每周的 c 和明细（最近 8 周）、预计达成两种模式的结果和用到的称重、过去 60 天新旧达成判定对照。只读，复制库的做法不变。

## 5. 界面（并入 deficit-unify PR B）
- 今日缺口卡片「全天消耗 ⓘ」：手表消耗的拆分，最后一行是「× 校正 c（一句话）」；c 未启用时显示进度句
- 「还要多少天 ⓘ」：
  1. 剩余：趋势体重 − 目标 = R kg
  2. 速度：最近 4 周 n 次称重的回归 = v kg/周（列出每次称重，被排除的灰显，并注明「和前一天趋势相差 ≥ 2 kg，已排除」）
  3. 天数：R ÷ (−v ÷ 7) = 天数；计划模式写「按计划每周 X kg」
  4. early 提示
- 「我的 → 减重目标」下面加一行「手表校正」：一句话 + ⓘ，ⓘ 写出 1.3 的四行算式和代入的数
- 算法说明页（deficit-unify 4.3）按本规格重写：去掉公式基础代谢、完整度、加权平均、连续记全，只剩「手表消耗」「校正系数」「缺口与额度」「连续达成」「预计达成」五节，每节一个虚构例子

## 6. 历史数据（上线后自动更新，不用迁移）
- 连续达成、历史最长、徽章、月历、热量趋势、预计达成的历史走势，都是每次打开页面时用原始数据（饮食记录、Garmin 数据、称重）现算的，不存结果。部署后打开页面，过去的日子就自动按新口径显示，不需要迁移脚本，也不用人手动操作
- 过去每一天的 c 取那一天所在那周周一算出的值。一周结束后它就不再变，所以历史达成不会每周跟着新的 c 来回改判。开始记录后头几周 c 还没启用，按 c = 1（手表原值）判
- 锁定（day_finish）只有部署之后点「今天吃完了」才会产生。之前点过的「今天吃完了」只存在手机本地，服务器上没有记录，所以过去的日子一律按实际缺口 ≥ 目标判定（deficit-unify 3.2 第 5 条）
- 「已庆祝」记录在手机本地，过去的日子不会补发迟到的庆祝
- 上线后第一次打开今日页时提示一次：「算法已更新：消耗改用手表数据并按你的体重校正，过去的达成已按新算法重新计算」（deficit-unify 开放问题 1 的决定），只提示一次，记在本设备

## 验收标准
### 手表消耗
- [ ] 过去的日子 W = active + Garmin bmr；Garmin bmr < 0.9 × b_ref → None；= 0.9 × b_ref → 有值
- [ ] 资料齐全（有身高、出生年、性别、体重）时也不使用公式基础代谢：W 与资料无关
- [ ] 今天 Ŵ 按 0.3；f = 1 且 active ≥ E 时 Ŵ = active + Garmin bmr

### 校正系数
- [ ] 同一周（周一到周日）内每天 c 相同；跨周一可能变化
- [ ] 窗口起点 = max(周一 − 28, 开始日 + 14)；开始日之后头 14 天的数据不参与
- [ ] 记全 13 天 → insufficient_logs；14 天（不连续）→ 可启用
- [ ] 有效称重 3 次 → insufficient_weigh_ins；首末相隔 13 天 → insufficient_span
- [ ] 可疑称重被排除，不计入次数，也不参与回归
- [ ] 例（虚构）：Ī = 1800，b = −0.05 kg/天（每周 −0.35），W̄ = 2000 → T = 2185，c = 1.0925
- [ ] T ÷ W̄ = 1.5 → c = 1.30，clamped = true；0.5 → 0.70
- [ ] W̄ 没有数据 → c = 1，no_watch_data
- [ ] 不满足条件时 sentence 是进度句，写出还差几天、几次；只差时间时写日期
- [ ] c 作用到 C、Ĉ、缺口、额度、月历、趋势页，各处一致（沿用 deficit-unify「同一天各处缺口相同」）

### 预计达成
- [ ] 称重 ≥ 4 次且相隔 ≥ 14 天 → mode = actual，天数 = ceil(R ÷ (−v ÷ 7))
- [ ] 否则 mode = plan，天数 = ceil(R ÷ (每周目标 ÷ 7))，reason = plan
- [ ] v ≥ 0 → days = None，reason = not_losing
- [ ] 开始日后 < 42 天且 actual → note = early
- [ ] 可疑称重不参与速度；explain.weigh_ins 里 used = false、suspect = true
- [ ] history 每天按同样规则；delta_vs_yesterday 不变
- [ ] eta_gain_days 按 2.3

### 历史数据
- [ ] 部署前已有的饮食和称重数据：不运行任何迁移，过去日子的月历状态、连续天数、预计达成历史都按新口径返回
- [ ] 过去某天的 c 等于它所在那周周一算出的 c；之后新增数据让本周的 c 变了，上周及更早日子的达成判定不变
- [ ] 没有锁定的过去日子按实际缺口判定

### 新用户
- [ ] 全新账号：第一天有手表数据就有额度（c = 1，进度句提示还差多少），预计达成为计划模式
- [ ] 没有任何称重：remaining 按目标为 None → no_goal 的处理不变

### 边界
- [ ] 时区：周一、开始日、窗口都按账号时区
- [ ] 多账号：c、称重、饮食只取本账号
- [ ] 缺失数据不当 0：W 为 None 的日子不进 W̄；没记全的日子不进 Ī

## 质量基准
不适用（确定性公式）。改了判定口径，冒烟时估算影响面（见下）。

## 怎么证明做对了（冒烟时 Lead 逐条核对，以家人账号为准）
- NAS 正式库副本：
  1. 最近 8 周每周的 c、启用与否、原因（PR 里只写是否启用和 c 的区间，不写具体值）
  2. 预计达成：模式、天数与「按最近称重速度」的旧参照是否一致（应相同）
  3. 最近 60 天达成判定：PR A 口径 vs 本规格口径，改判天数
  4. explain 手算：R ÷ (−v ÷ 7) = 天数；c 的四行算式代回 = c
- 耗时：今日页接口与 PR A 相比增加 ≤ 30%

## 涉及文件
- src/garmin_recovery/metrics/energy.py、src/garmin_recovery/report/energy.py、src/garmin_recovery/web/app.py
- scripts/weight_check.py
- tests/…
- 界面文件见 deficit-unify PR B

## 开放问题（2026-12-25 已决定：全部按建议）
1. **c 多久更新一次**：建议每周一更新，一周内额度稳定，用户不会觉得每天都在变。另一种是每天按最近 28 天滚动更新，反应快一天，但额度天天小幅变动
2. **开始日**：建议取第一条饮食记录。另一种是让用户在「减重目标」里填开始日期，更准，但新用户要多填一项
3. **可疑称重**：建议自动排除，并在 ⓘ 里灰显说明。另一种是只标出、不排除，由用户自己去删
4. **±30% 上限**：建议 ±30%。家人账号按手表算时，估计需要的修正在这个范围内；超出时提示检查 Garmin 资料

## 澄清（2026-12-25，Lead，写测试时发现）
1. `latest_kg`（最近一次选用的称重）保留：weight_progress 顶层和 explain 里都有
2. explain 总是返回，带 `reason`（与顶层相同）；没有目标时 reason = no_goal，算不出的字段为 None
3. `explain.weigh_ins` 每天一条（当天选用的那次称重）；同一天没被选用的称重不列。used = 在窗口内且不是可疑称重
4. 进度句：记全天数或称重次数还不够时，写还差几天、几次（「再记 X 天饮食、称 Y 次体重后……」）；两者都够、只差时间（首末称重跨度不足 14 天）时写「X 月 X 日起开始校正，期间请继续记录和称重」，日期 = 不早于下周一、不早于开始日 + 29、不早于首次有效称重 + 15 的第一个周一（2026-12-25 按测试修订）
5. 以 0.3 的公式为准：f = 1、今天 Garmin bmr = b_ref、active ≥ E 时 Ŵ = active + Garmin bmr。今天 bmr 高于 b_ref 时 Ŵ 用 b_ref（第二天的 W 用原值，允许这点差异）。验收那一条按这个理解
6. b_ref 为 None（没有历史）时：b_ref 取今天的 Garmin bmr，f = 1（沿用旧行为）；今天 bmr 也为 None → Ŵ = None。删去「÷ f 估全天」的说法
7. `burn_kcal` = round(W)（今天为截至目前的 active + Garmin bmr）；`bmr_kcal` = round(b_ref)；`bmr_source` 恒为 "garmin"
8. 计划模式下每周目标 ≤ 0：days = None，reason = plan
9. clamped 只在 raw_ratio 严格超出 [0.70, 1.30] 时为 true；正好等于边界为 false
10. 原因不为 None 时，明细里能算的项照常给出，算不出的为 None
11. 没有任何饮食记录（没有开始日）：window_start、earliest_window_start 为 None，window_end 仍为周一 − 1，logged_days = 0，reason = insufficient_logs，进度句写「开始记录饮食后，满 4 周会用你的实际体重校正手表」
12. 没有目标（no_goal）或已达成（goal_reached）时 eta_gain_days = None（「让目标近了几天」没有意义）；fat_g_today 照常
