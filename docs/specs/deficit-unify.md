# 规格：缺口口径统一、达成锁定、预计达成计算过程（deficit-unify）

- 状态：PR A 已完成（2026-12-25，PR #61）；PR B 界面进行中（#60）。消耗来源、k、预计达成的部分已被 energy-simple.md 取代
- 分支：feat/deficit-unify（PR A 后端）、feat/deficit-unify-ui（PR B 界面）
- 来源：2026-12-25 家人反馈两个问题（只记结论，不记具体数值）：
  1. 剩余体重不多，预计达成却要几百天，她无法自己核对
  2. 晚上点「今天吃完了」时拿到了连续达成徽章，第二天醒来就不见了。她是按系统给的「还可以吃」吃的
- 用户决定（2026-12-25）：
  - 徽章在点「今天吃完了」时按当时的额度锁定，之后不再改判
  - 「缺口」统一成一种算法（本规格第 1 节）
  - 吃回比例只作用在比平时多做的运动上（第 2 节）
  - 基础代谢保持公式值（不改 deficit-streak 0.3），在计算过程里写明来源
- 取代：deficit-streak.md 1.2（预计全天消耗 P）、1.3（今日可吃额度）、1.4（达标判定）、3.2 里「今天吃完了」只存在本设备的做法；
  deficit-health.md 和 deficit-streak.md 里「吃回比例双向生效」的说法。合并后在这两份规格里各加一行「已被 deficit-unify.md 取代的部分」

## 背景：两个问题的原因（代码审查结论）

### 徽章消失
1. **同步时刻**：定时同步在 09:00 和 21:00。晚上点「今天吃完了」时，数据来自 21:00 那次同步。第二天 09:00 前，昨天的 Garmin 基础代谢只有约 21/24，完整度 f < 0.9，`adjusted_burn` 返回 None，`met()` 返回 None（跳过）。于是 `streak.current` 少 1，`yesterday_met = False`，徽章熄灭。09:00 同步后才重新判定
2. **今天的估算偏乐观，第二天又按实际改判**：今天 N = k × max(B − Ē, S − E)，取「14 天平均」和「截至目前」里较大的。活动比平时少的日子（正是第二天会被改判的日子）估算偏高。她照额度吃，缺口正好卡在 D 上，第二天按实际全天消耗一算就不够了

### 预计天数偏长、无法核对
同一个「缺口」现在有 4 种算法：

| 位置 | 现在的公式 | 运动怎么计 |
|---|---|---|
| 今日卡片（今天） | k × max(B − Ē, S − E) + Ē + r × (E − Ē) − 摄入 | 平时运动 + r × 差额 |
| 连续达成、月历（过去的日子） | k × (S − E) + Ē + r × (E − Ē) − 摄入 | 同上 |
| 预计达成（加权平均缺口） | k × S − 摄入 | 实际 |
| 热量趋势页 `kcal_trend`、`EnergyDay.deficit_kcal` | 摄入 − S（不乘 k，符号相反） | 实际 |

例（虚构）：平时运动 Ē = 300，当天休息 E = 0，非运动消耗 1500，摄入 1350，r = 50%，k = 1，D = 275。
徽章和月历算出缺口 300（判达成），预计达成算 150，趋势页显示 −150。休息日多算了一半没做的运动，所以她天天达成，预计天数却降得很慢。
基础代谢用公式值，比 Garmin 低约 25%（weight-fix 背景第 4 条），这让所有缺口都偏小。这是口径问题，本规格不改，只在计算过程里写明（见开放问题 3）。

## 目标
1. 全系统只有一个「缺口」：校准后的实际全天消耗 − 摄入。今天的预计缺口估的也是这个数，越到晚上越接近实际
2. 按额度吃完，实际缺口一定不少于目标（估算误差除外）
3. 点了「今天吃完了」并且达成，就锁定为达成，第二天不会消失；没点的日子按实际缺口判定，数据没同步完时显示「待确认」，不熄灭徽章
4. 预计达成天数旁边有一个 ⓘ，点开能看到完整的计算过程和用到的每一天，她能自己用计算器核对

## 非目标
- 不改基础代谢的来源（仍按 deficit-streak 0.3：资料齐全用公式 F，否则用 Garmin 参考值）
- 不改校准系数 k 的算法、7700 kcal/kg、加权平均的窗口（30 天）和半衰期（7 天）
- 不改同步时刻（09:00、21:00），见开放问题 2
- 不做补点：「今天吃完了」只能对今天点，不能给过去的日子补点
- 健康习惯分、恢复分、负荷不受影响

## 0. 符号
| 符号 | 含义 |
|---|---|
| k | 当天的校准系数（`calibration_for(day)`，不变） |
| S' | 修正后全天消耗（deficit-streak 0.3，不变）；今天为截至目前 |
| f | 当天完整度（deficit-streak 0.3，不变） |
| E | 当天运动消耗合计（activity.kcal 之和） |
| Ē | 平时运动消耗：过去 14 天有消耗数据的日子的 E 平均（不变） |
| M | 当天使用的全天基础代谢（F 或 b_ref，`bmr(day)`，不变） |
| Ā | 平时非运动活动消耗：过去 14 天有消耗数据的日子 max(0, S' − M − E) 的平均；没有这样的日子 → None |
| D | 目标缺口 = 每周目标减重 × 7700 / 7（不变） |
| r | 吃回比例 eat_back_pct / 100 |

## 1. 统一的缺口（metrics/energy.py 纯函数）

### 1.1 校准后全天消耗 C
- **过去的日子**：C = k × S'；S' 为 None → C = None（没有消耗数据）
- **今天（预计）**：
  ```
  已发生的非运动活动  a = max(0, S' − M × f − E)
  预计全天消耗        Ĉ = k × (M + a + (1 − f) × Ā + E)
  ```
  含义：基础代谢按全天算；非运动活动 = 已经发生的 + 剩下时间按平时速度补；运动只算已经做的。
  f = 1 时 Ĉ = k × S'（与过去的日子一致）。Ā 为 None 时按 0 计。今天 S' 为 None（步数为空）时 Ĉ = k × (M + Ā + E)；M 也为 None → Ĉ = None
- 取代 `projected_burn`：去掉 max()，也去掉 Ē + r × (E − Ē)（吃回只影响额度，见第 2 节）

### 1.2 缺口
```
缺口 = C − 摄入        （今天用 Ĉ；正数 = 有缺口）
```
今日卡片、当天卡片、月历、预计达成的加权平均、每日反馈（减脂克数、目标近了几天）、热量趋势页的柱顶数字和「平均缺口」「理论减重」都用这一个值。
`EnergyDay.deficit_kcal` 与 `deficit_today` 合并为同一个字段（见接口定义），符号统一为正数 = 有缺口。

## 2. 可吃额度（取代 deficit-streak 1.3）
```
多做的运动  X⁺ = max(0, E − Ē)                 （Ē 为 None → X⁺ = 0）
原始额度    Q₀ = round(C − D − (1 − r) × k × X⁺)
额度        Q  = max(安全下限, Q₀)              （下限：女性 1200，其他 1500，不变）
```
- 休息日或运动比平时少：额度按实际消耗算，不再按平时运动量计
- 运动比平时多：只吃回 r 倍的多出部分，其余留作缺口
- 由此：摄入 ≤ Q₀ ⇔ 缺口 ≥ D + (1 − r) × k × X⁺ ≥ D
- 还可以吃 = Q − 已吃；走路换算、`floor_applied` 规则不变
- 对外字段 `eat_back_kcal` = r × k × X⁺（≥ 0），`extra_exercise_kcal` 仍为 E − Ē（可为负，只用于显示「比平时少」）

## 3. 达成判定与锁定（取代 deficit-streak 1.4、3.2 的本机存储）

### 3.1 锁定
- 新表（NutritionStore 建表，旧库打开时自动创建）：
  ```
  day_finish(account_id INTEGER, day TEXT, intake_kcal REAL, budget_raw_kcal REAL,
             projected_burn REAL, target_deficit REAL, met INTEGER, finished_at TEXT,
             PRIMARY KEY (account_id, day))
  ```
- `POST /api/today/finish`：对账号时区的「今天」写入一行（已有则覆盖），值取当时的 Ĉ、Q₀、D、已吃合计；
  met = 1 当且仅当 记录完整（有饮食记录且没标没记全）且 Ĉ 不为 None 且 已吃 ≤ Q₀
  （触发安全下限时按 Q₀ 判，下限不让人「达成」，与现在一致）。返回 `{met, intake_kcal, budget_raw_kcal}`
- `DELETE /api/today/finish`：删掉今天的那一行（「撤销」按钮）
- **失效**：某天的饮食记录被增、删、改，或标/取消「没记全」，删除该天的 day_finish 行（在 NutritionStore 对应方法里做，和写记录在同一个事务）
- 只能锁今天：请求里不带日期，服务器按账号时区取今天

### 3.2 某天是否达成（过去的日子）
按顺序判断：
1. 有 day_finish 行 → 用它的 met（锁定，不再按后来的数据改判）
2. 记录不完整 → False（不变）
3. S' 为 None，且这一天是昨天或前天（数据可能还没同步完）→ **pending（待确认）**
4. S' 为 None，更早的日子 → None（跳过，不变）
5. 否则 → 缺口 = k × S' − 摄入 ≥ D（等于也算）

pending 在连续计算里按「暂时算达成」处理：不中断，也计入 current。这样第二天 09:00 前徽章不会熄灭；同步后如果变成未达成，再按实际显示。
`streak_info` 返回里加 `yesterday_status`：met / pending / missed / skipped，`yesterday_met` 保持 = (yesterday_status == met)，迟到的庆祝只在 met 时触发。

### 3.3 今天
- 今日页的「今天是否达成」改为读服务器：`energy.finish = {met, intake_kcal, budget_raw_kcal, finished_at} | null`。localStorage 里的 `gr.done` 不再使用（读到旧值直接删除）
- 「已庆祝」仍记在本设备（只影响撒花，不影响计算）

### 3.4 月历
- status 增加 `pending`（规则同 3.2 第 3 条）；met / near / missed 按 3.2 判定。near 的阈值不变（缺口 ≥ 0.7 × D）
- 每天加 `locked: bool`（有 day_finish 行）。锁定为达成的日子，即使后来的实际缺口 < D 也显示达成，详情里另外显示实际缺口
- summary.total_deficit_kcal 改为完整日子的统一缺口之和

## 4. 预计达成的计算过程

### 4.1 接口
`weight_progress()` 和 `eta_trend()` 的 progress 增加 `explain`（只对「今天」那一天生成，history 里不带）：
```
explain = {
  "trend_kg", "latest_kg", "target_kg",
  "remaining_kg":   trend_kg − target_kg,
  "kcal_needed":    remaining_kg × 7700,
  "avg_deficit":    A（加权平均缺口）,
  "days":           ceil(kcal_needed ÷ A)（与主数字一致）,
  "window_start", "window_end", "half_life_days": 7,
  "used": [ {"day", "intake", "burn": k × S', "k", "deficit", "age", "weight": 0.5^(age/7),
             "share": weight ÷ Σweight} ...（日期升序）],
  "excluded": [ {"day", "reason": "incomplete" | "no_watch_data"} ...],
  "bmr": {"source": "formula" | "garmin", "kcal": 今天的 M, "gap_pct": bmr_gap_pct},
  "calibration": {"k": 今天的 k, "reason": 未启用原因或 null},
  "by_weight": {"latest_kg", "rate_kg_per_week", "days": weight_eta_days, "points": 计入的称重次数, "span_days"}
}
```
没有目标、没达到 7 个完整日等情况，`explain` 仍返回已知的部分，并带 `reason`（同 eta 的 reason）。

### 4.2 界面
- 今日页「减重进度」和趋势页「预计达成」的天数旁边加 ⓘ 按钮，点开一个面板，按步骤写：
  1. 剩余：趋势体重 − 目标 = 剩余 kg（另外注明最近一次称重值，以及趋势体重为什么和它不同：趋势线是平滑后的体重）
  2. 需要的总缺口：剩余 × 7700 = N kcal
  3. 平均每天缺口：最近 30 天里计入 n 天的加权平均 = A；下面列出每一天：日期、摄入、消耗、缺口、权重占比；不计入的日子列出原因
  4. 天数：N ÷ A = 天数（向上取整）
  5. 口径说明：消耗 = k × 手表修正消耗；基础代谢来源（公式 / Garmin）和值；k 是否启用、原因；口径差 ≥ 15% 时的提示（沿用 bmrGapTip）
  6. 参照：按最近称重速度的天数和它的算法
- 数字的取整规则要让她能核对：每天的缺口和权重占比在面板里显示的值，加权平均后与 A 的差 ≤ 1 kcal
- 今日/当天缺口卡片：「缺口」「全天消耗（今天为预计全天消耗）」「可吃额度」「还可以吃」每个数字旁边都加 ⓘ，点开显示该数字的算式，代入当天的实际数值：
  - 全天消耗：今天为 Ĉ 的拆分（基础代谢 M 及来源、已发生的活动 a、剩下时间按平时补的 (1 − f) × Ā、运动 E、k）；过去的日子为 k × S' 的拆分（Garmin 活动消耗、M × f、k）
  - 缺口：全天消耗 − 已吃
  - 可吃额度：全天消耗 − D − (1 − r) × k × X⁺，触发安全下限时写明
  - 还可以吃：额度 − 已吃
  - 每个弹层底部写 k 的状态（已启用 / 未启用及原因，见 4.4）
- 月历点选某天的详情、热量趋势页的「平均缺口」「理论减重」旁边同样加 ⓘ（平均缺口列出计入的日子；理论减重 = Σ缺口 ÷ 7700）
- 算式统一用「公式一行 + 代入数值一行 + 结果」的格式，数值按显示精度取整，手算结果与显示值相差 ≤ 1

### 4.4 校准系数的说明文字
k 未启用时写明原因和进度，例：「校准未启用：需要连续 14 天饮食记全且有手表数据，目前最长连续 6 天」。
「记全」= 当天有饮食记录、没标「没记全」、手表数据完整（S' 不为 None）；体重不需要每天称，只要区间开始前和结束时有趋势体重。
`explain.calibration` 增加 `longest_run`（最近 28 天里最长的连续记全天数）和 `need: 14`。

### 4.3 算法说明页
algorithms.html 和 docs/algorithms.md 按本规格重写以下各节，每节都是「公式 + 一个代入虚构数字的完整例子」，例子里的数字前后能对上（同一个虚构的人、同一天）：基础代谢（公式 / Garmin、完整度 f）、全天消耗（过去的日子 / 今天预计）、校准系数 k（启用条件、「记全」的含义、±20% 上限）、缺口、可吃额度与吃回、连续达成（锁定、待确认）、预计达成（加权平均、权重占比、按称重速度的参照）。各个 ⓘ 弹层底部链接到对应一节。

## 接口定义（汇总）

### PR 划分
- **PR A 后端**（feat/deficit-unify）：metrics、report、nutrition store、API、scripts/weight_check.py
- **PR B 界面**（feat/deficit-unify-ui）：前端各 ⓘ 弹层、今日/月历待确认状态、algorithms.html、docs/algorithms.md、去掉 `deficit_kcal` 旧字段
- 旧测试里断言被取代公式的（deficit-streak 1.2–1.4、3.2 本机存储，deficit-health 的吃回双向），由 Tester 按本规格改写或删除，并在 PR 里逐个列出改了哪个测试、对应本规格哪一条

### metrics/energy.py（纯函数）
- `projected_burn_today(s_prime: float | None, bmr: float | None, fraction: float | None, exercise: float, avg_nonex_active: float | None, k: float) -> float | None`
  - s_prime 不为 None：f = fraction（None 按 1），a = max(0, s_prime − bmr × f − exercise)，返回 k × (bmr + a + (1 − f) × (avg_nonex_active or 0) + exercise)；bmr 为 None → None
  - s_prime 为 None：bmr 为 None → None；否则 k × (bmr + (avg_nonex_active or 0) + exercise)
- `deficit(burn: float | None, intake: float | None) -> float | None`：任一为 None → None，否则 burn − intake
- `budget(burn: float | None, exercise: float, usual_exercise: float | None, k: float, weekly_rate_kg: float, eat_back_pct: int, sex: str | None) -> tuple[int | None, int | None, bool]`
  - 返回 (Q, Q₀, floor_applied)，公式见第 2 节；burn 为 None → (None, None, False)
- 删除 `projected_burn`、`daily_budget`、`suggested_intake`、`deficit_met`（无其他调用方）。其余函数（ema、calibration、eta_days、streak、best_streak、adjusted_burn 等）签名不变
- `streak()` / `best_streak()` 的输入允许 `"pending"`：按 True 计（3.2）

### report/energy.py
- `EnergyDay` 字段（与现在同名的含义按本规格更新）：
  - `projected_burn`：今天为 Ĉ，过去的日子为 C = k × S'（可为 None）
  - `deficit_today`、`deficit_kcal`：都等于统一缺口（`deficit_kcal` 在 PR B 删除）；记录不完整的过去日子仍给出数值（只是不计入达成和平均）
  - `suggested_kcal` = Q，新增 `budget_raw_kcal` = Q₀
  - `remaining_kcal` = Q − 已吃；`remaining_deficit` = max(0, D − 缺口)
  - `eat_back_kcal` = r × k × X⁺；`extra_exercise_kcal` = E − Ē（可为负，Ē 为 None → None）
  - 新增 `finish: dict | None`：今天的 day_finish 行 `{met: bool, intake_kcal, budget_raw_kcal, projected_burn, target_deficit, finished_at}`；只在 day == today 时给，其余为 None
  - 新增 `burn_breakdown: dict | None`：
    - 今天：`{"kind": "today", "bmr", "bmr_source", "fraction", "active_so_far", "rest_fill", "exercise", "k", "total"}`（active_so_far = a，rest_fill = (1 − f) × Ā，total = Ĉ）
    - 过去：`{"kind": "past", "garmin_active", "bmr", "bmr_source", "fraction", "bmr_part", "k", "total"}`（bmr_part = M × f，total = C）
    - 没有消耗数据 → None
  - `streak` 增加 `yesterday_status`：`"met" | "pending" | "missed" | "skipped"`，没有饮食记录的账号为 `"skipped"`
- `deficit_calendar()` 每天增加 `locked: bool`；status 增加 `"pending"`；summary 的 met_days 计锁定达成和实际达成，pending 不计入 met_days 和 complete_days
- `weight_progress()` 和 `eta_trend()["progress"]` 增加 `explain`（4.1、4.4）
- `kcal_trend()`：points.value = 统一缺口（正数 = 缺口，今天和不完整的日子为 None），summary.avg_deficit、theoretical_kg（= Σ缺口 ÷ 7700）用统一缺口

### nutrition/store.py
- `finish_day(account_id: int, day: date | str, *, intake_kcal: float, budget_raw_kcal: float | None, projected_burn: float | None, target_deficit: float, met: bool) -> None`（同一天覆盖）
- `unfinish_day(account_id: int, day: date | str) -> None`
- `finish_of(account_id: int, day: date | str) -> dict | None`
- `finishes_between(account_id: int, start: date, end: date) -> dict[str, dict]`
- `add_log`、`update_log`（改日期时新旧两天都删）、`delete_log`、`log_combo`、`set_incomplete` 删除受影响日子的 day_finish 行

### web/app.py
- `POST /api/today/finish` → 200 `{met, intake_kcal, budget_raw_kcal, projected_burn, target_deficit, finished_at}`
- `DELETE /api/today/finish` → 200 `{"ok": true}`（今天没有锁定也返回 200）
- 未登录 → 401（同其他接口）；`/api/today` 的 energy 带 `finish`、`burn_breakdown`

## 验收标准

### 统一缺口
- [ ] 同一天（过去），今日/当天卡片、月历、预计达成 used 列表、热量趋势页的缺口完全相同，= k × S' − 摄入
- [ ] 文首例子（Ē = 300，E = 0，非运动 1500，摄入 1350，r = 50%，k = 1）：各处缺口都是 150
- [ ] 今天 f = 1 且 S' ≥ M + E 时 Ĉ = k × S'；f = 0.5 时 Ĉ = k × (M + a + 0.5 × Ā + E)
- [ ] 今天截至目前的活动低于平时（a < f × Ā）时，Ĉ < 现在的 max() 算法（回归：不再取较大值）
- [ ] Ā 为 None（没有 14 天数据）时按 0；M 为 None 且 S' 为 None → Ĉ = None，卡片显示「暂时算不出额度」
- [ ] a 不出现负数（S' − M × f − E < 0 时 a = 0）

### 额度
- [ ] E ≤ Ē：Q₀ = round(C − D)
- [ ] E > Ē：Q₀ = round(C − D − (1 − r) × k × (E − Ē))；r = 100% 时 Q₀ = round(C − D)
- [ ] 摄入 = Q₀ 时缺口 ≥ D（任意 E、Ē、r、k）
- [ ] 安全下限：Q₀ < 下限 → Q = 下限、floor_applied = True；Q₀ = 下限不算触发

### 锁定与达成
- [ ] POST finish：记录完整且 已吃 ≤ Q₀ → met = 1；已吃 > Q₀ → met = 0；触发下限且 Q₀ < 已吃 ≤ 下限 → met = 0
- [ ] 锁定达成后，第二天该日实际缺口 < D，连续达成和月历仍判达成，月历 locked = true
- [ ] 锁定后增、删、改当天饮食记录，或标「没记全」→ 锁定被删除，按 3.2 第 2–5 条判定
- [ ] DELETE finish 后今天的 finish 为 null
- [ ] finish 只作用于本账号：A 账号锁定不影响 B 账号（查询带 account_id）
- [ ] 没点「吃完了」的昨天，S' 为 None（f < 0.9）→ yesterday_status = pending，current 计入这一天；前天同样；三天前及更早 → 跳过（None）
- [ ] 模拟「21:00 同步后点吃完了 → 第二天 08:00 打开」：连续天数与前一晚显示的相同，徽章不熄灭
- [ ] 模拟「09:00 同步拿到完整数据，没锁定，实际缺口 < D」：yesterday_status = missed，current 按实际
- [ ] 旧的 `gr.done` localStorage 值被忽略并删除

### 预计达成计算过程
- [ ] explain.days = weight_progress.days；kcal_needed = remaining_kg × 7700
- [ ] Σ(share × deficit) 与 avg_deficit 的差 < 0.01；Σ share = 1
- [ ] used 里每一天的 deficit 与该天月历的 deficit 相同
- [ ] excluded 列出窗口内每个不计入的日子和原因；used + excluded = 窗口天数（30）
- [ ] 没有目标 → explain.reason = no_goal；完整日 < 7 → reason = insufficient_days，used 仍列出
- [ ] 界面：点 ⓘ 打开面板，6 个步骤齐全；面板里显示的数字按显示精度手算，与主数字一致（取整后差 ≤ 1 天）

### 边界
- [ ] 时区：「今天」「昨天」按账号时区；跨 UTC 日界的饮食记录归属不变
- [ ] 缺失数据不当 0：S' 为 None 的日子不进 used，不进平均
- [ ] 重复 POST finish 只保留一行

## 质量基准
不适用（确定性公式）。但改了判定口径，派发前按 lead.md 的要求估算影响面，见下一节。

## 怎么证明做对了（冒烟时 Lead 逐条核对）
- 数据：NAS 正式库的副本（两个账号），在容器里运行，只汇报统计
- 看什么：
  1. 最近 60 天每个账号：旧口径和新口径判达成的天数、改判的天数（旧达成→新未达成、反之）
  2. 预计达成：旧口径天数、新口径天数；explain 手算核对一次（Σ share × deficit = A，N ÷ A = 天数）
  3. 今天的 Ĉ 在 09:00、15:00、21:00 三次同步后的值，与第二天的实际 C 比较（只报差值占比）
  4. 21:00 同步后锁定 → 第二天 09:00 前打开，连续天数不变
- 上限：今日页接口耗时与现在相比增加 ≤ 30%（explain 只对今天生成）

## 涉及文件
- src/garmin_recovery/metrics/energy.py
- src/garmin_recovery/report/energy.py
- src/garmin_recovery/nutrition/store.py
- src/garmin_recovery/web/app.py
- src/garmin_recovery/web/static/{deficit.js,streak.js,progress.js,app.js,pages/today.js,pages/trend.js,pages/me.js,algorithms.html}
- docs/algorithms.md、docs/specs/deficit-streak.md、docs/specs/deficit-health.md（加取代说明）
- scripts/weight_check.py（输出改用新口径，并加一段旧/新对照，供冒烟用）
- tests/...

## 开放问题（2026-12-25 已决定：全部按建议）
1. **改判历史**：新口径会重算过去所有没有锁定的日子（过去从没有锁定记录），历史最长连续、月历可能变化，通常是变少（休息日不再多算运动）。建议：接受，上线时在今日页提示一次「算法更新，历史达成按新口径重算」。另一种是上线前的日子全部冻结为旧结果，要多存一张表
2. **同步时刻**：有了 pending 之后，早上打开不会再熄灭徽章，但「待确认」要等到 09:00。建议：先不改；如果她经常早于 09:00 看，再在 docker-compose 里把同步时刻加一个 06:00（配置项已有，不用改代码）
3. **基础代谢口径**：本规格按决定保持公式值。她的公式值比 Garmin 低约 25%，k 最多纠正 20%，且要连续 14 天记全才启用，所以预计天数仍可能偏长。计算过程面板会把这一点写出来。建议：冒烟时把新口径的预计天数和「按称重速度」的天数一起报给你，差距仍大时再单独决定
4. **pending 算不算进连续天数**：建议算（3.2），否则早上仍会少 1。代价是 09:00 后改判为未达成时，天数会从早上的值掉下来；但没点「吃完了」的日子才会这样

## 澄清（2026-12-25，Lead，写测试时发现）
1. `budget(burn, …)` 的 burn 是已经乘过 k 的 C（今天为 Ĉ）
2. Ē 为 None 或 burn 为 None 时 X⁺ = 0，`eat_back_kcal` = 0（不再是 None）
3. 当天没有饮食记录：report 层按已吃 = 0 计，`deficit_today` = `deficit_kcal` = C − 0（C 为 None 时为 None）；这种日子记录不完整，不计入达成、平均和 used
4. `update_log` 不支持改日期，删掉「改日期时新旧两天都删」，只删记录所在那天
5. `finish_of` 返回字段与 `EnergyDay.finish` 相同（met 为 bool）；`finishes_between` 包含两端，键为 ISO 日期字符串
6. POST finish 忽略任何日期参数，总是锁账号时区的今天，返回 200
7. 今天 S' 为 None 但 M 有值：`burn_breakdown` 仍为 today 拆分，fraction = 0、active_so_far = 0、rest_fill = Ā（或 0），total = Ĉ
8. 锁定为未达成的日子，月历 status 按实际缺口给 near / missed（不会是 met）；锁定日子的 `deficit` 是实际缺口
9. `yesterday_status = skipped` 只用于没有任何饮食记录的账号，或昨天 S' 为 None 且已超出 pending 范围的情况；有记录但昨天没记 → missed
10. `explain.calibration.longest_run` 的窗口 = today − 28 到 today − 1（与校准窗口相同）；`by_weight` 的窗口与 `weight_rate` 相同（最近 28 天含今天），points = 窗口内被选用称重的次数，span_days = 首末称重相隔天数；一天既不完整又没有手表数据时 excluded.reason = incomplete
11. 「摄入 = Q₀ 时缺口 ≥ D」允许 Q₀ 取整带来的 0.5 kcal 误差
