# 规格：饮食记录与减重分析（nutrition-weight）

- 状态：已完成（2026-11-21，PR #14 #17）
- 分支：feat/nutrition-weight
- 依赖：ingest-garmin（已合并，提供消耗和 Garmin 体重）、web（登录、API 框架、饮食页外壳）
- 相关：ADR-003（多用户）；设计依据 docs/design/ui-mockup.html（饮食页、今日页热量环、趋势页热量缺口和体重图）

## 目标
帮助家人减重：记录每天吃了多少，结合 Garmin 的消耗数据和体重，看清热量缺口和真实的体重趋势，
并给出安全的建议摄入量。

## 非目标（本期）
- 拍照识别食物、条码扫描（后期再做）
- 营养素的精细分析（只做卡路里；蛋白质/脂肪/碳水选填，只显示合计）
- 导入食物数据库（常用食物由每个人自己积累）
- 写回 Garmin、提醒推送（见"已决定的问题"）

## 已决定的问题（2026-11-21 用户确认）
1. **网页录入的体重不写回 Garmin**（本期）。原因：写入 Garmin 会产生另一条同步路径，容易重复；
   以后需要时另写规格
2. **建议摄入的下限**：女性 1,200 kcal/天、男性 1,500 kcal/天。算出来低于下限时显示下限，并提示
   "目标减重速度过快，已按安全下限给出建议"
3. **本期不做提醒**（iOS 上 PWA 推送受限）。改为在饮食页显示"今天还没记录晚餐"这类提示
4. **手动记录放独立的表**，不和 Garmin 同步来的数据混在一起：`food_log`、`food_item`、`manual_weigh_in`。
   ingest 的 rebuild 和范围删除只动 Garmin 来源的表，不会误删手动记录

## 功能
### 1. 饮食记录
- 按餐记录：早餐 / 午餐 / 晚餐 / 加餐
- 两种输入：
  - **手动输入**：食物名 + 卡路里（蛋白质/脂肪/碳水选填），可勾选"存为常用"
  - **从常用食物选**：一键添加一份，份数可改（0.5、1、1.5、2…）；常用食物按使用次数排序
- 可以修改、删除；可以补记过去 7 天内的任意一天
- **"这天没记全"**开关：打开后这天不参与缺口和校准计算（趋势图上标为"漏记"）。
  没有任何记录的天自动视为漏记

### 2. 体重
- 来源：Garmin 同步的 weigh_in（source=garmin）+ 网页录入的 manual_weigh_in
- 每天取**本地时间最早的一次**称重（早晨空腹最有参考价值）；同一时刻两边都有时以手动为准
- 趋势线：每日体重的**指数移动平均**，α = 0.25（约等于 7 天平均）；没有称重的天沿用前一天的趋势值，不画点

### 3. 减重分析
```
每日消耗   = daily_stats.total_kcal（Garmin 估算：基础代谢 + 活动）
每日缺口   = 摄入 − 消耗                       （只算记录完整的天）
理论减重   = Σ 缺口 / 7700                      （kg，负数表示减重）
校准区间   = 最近 28 天内，最长的一段"连续记录完整"的日子（漏记的天会把区间切断）
             区间长度 ≥ 14 天时启用校准，否则 k = 1，原因 calibration_insufficient_days
校准系数 k = 实际隐含消耗 / 区间内 Garmin 平均消耗，限制在 0.80–1.20
             实际隐含消耗 = (区间内 Σ 摄入 − 区间内趋势体重变化 × 7700) / 区间天数
             趋势体重变化 = 区间最后一天的趋势值 − 区间开始前一天的趋势值
             （摄入、消耗、体重变化都取同一段连续区间，漏记日期的体重变化不会被计入）
建议摄入   = k × 最近 14 天平均消耗 − 每周目标减重 × 7700 / 7
             再应用安全下限（女 1200 / 男 1500）
```
- 今日页热量环 = 今日摄入 / 建议摄入；**≤ 100% 绿色，> 100% 红色**（样稿已确认）

## 数据（新增表，全部按 account_id 隔离）
```sql
food_item(account_id, id INTEGER PRIMARY KEY, name TEXT, kcal_per_serving REAL, serving_desc TEXT,
          protein_g REAL, fat_g REAL, carbs_g REAL, use_count INT, created_at TEXT)
food_log(account_id, id INTEGER PRIMARY KEY, day TEXT, meal TEXT, food_item_id INT NULL, name TEXT,
         servings REAL, kcal REAL, protein_g REAL, fat_g REAL, carbs_g REAL, created_at TEXT)
food_day(account_id, day TEXT, incomplete INT, PRIMARY KEY(account_id, day))   -- "这天没记全"
manual_weigh_in(account_id, id INTEGER PRIMARY KEY, ts_utc TEXT, weight_kg REAL, body_fat_pct REAL, created_at TEXT)
weight_goal(account_id PRIMARY KEY, target_kg REAL, weekly_rate_kg REAL, start_day TEXT)
```
meal ∈ breakfast / lunch / dinner / snack。food_log 保存记录当时的卡路里快照，之后修改常用食物不影响历史记录。

## Python 接口
```python
# garmin_recovery/metrics/energy.py（纯函数）
def ema(values: Sequence[float | None], alpha: float = 0.25) -> list[float | None]
def calibration(intakes: Sequence[float | None], burns: Sequence[float | None],
                trend_kg: Sequence[float | None], complete: Sequence[bool],
                min_days: int = 14) -> tuple[float, str | None]          # (k, 未启用原因)
    # intakes、burns、complete 是最近 28 天（按天对齐，最后一项是今天之前的最后一天）；
    # trend_kg 比它们多一项，共 29 项：trend_kg[0] 是窗口开始前一天的趋势值，trend_kg[i+1] 对应第 i 天。
    # 函数内部找最长连续完整区间；区间开始前一天的趋势值为 None 时不启用校准（原因 calibration_no_trend）
def suggested_intake(avg_burn: float, k: float, weekly_rate_kg: float, sex: str | None) -> tuple[int, bool]
    # (建议摄入, 是否触发了安全下限)

# garmin_recovery/nutrition/store.py（读写数据库，按 account_id）
# 增删改查 food_log、food_item、food_day、manual_weigh_in、weight_goal；每个方法第一个参数是 account_id

# garmin_recovery/report/energy.py
def energy_day(store, account_id, day) -> EnergyDay        # 摄入、消耗、缺口、建议、是否完整、各餐
def weight_series(store, account_id, start, end) -> list[WeightPoint]   # 每天：称重值或 None、趋势值
```

## API（在 web 规格的框架上新增）
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /api/food?date= | 当天各餐记录、汇总、建议摄入、常用食物（按使用次数排序） |
| POST | /api/food/log | 添加一条（手动或从常用食物）；`save_as_item` 为真时同时存为常用 |
| PATCH / DELETE | /api/food/log/{id} | 修改份数、卡路里、餐别 / 删除 |
| PUT | /api/food/day/{date} | `{incomplete: bool}` |
| GET / POST / DELETE | /api/food/items[/{id}] | 常用食物管理 |
| POST | /api/weight | 录入体重 `{weight_kg, body_fat_pct?, time?}` |
| GET / PUT | /api/goal | 目标体重、每周减重速度 |

/api/today 和 /api/trends（kcal、weight）使用 report/energy.py 的结果。

## 与 web 的衔接（2026-11-21，Lead 补充）
本 PR 补上 web 规格里暂缓的三处（见 web.md「与 nutrition-weight 的范围划分」）：
- `/api/today` 的 `energy` 字段：`{intake_kcal, burn_kcal, suggested_kcal, remaining_kcal, deficit_kcal, ratio, status, floor_applied, complete, meals}`，
  status ∈ `under`（≤ 100%，绿色）/ `over`（> 100%，红色）；没有任何饮食记录时 intake_kcal = 0、complete = false
- `/api/trends?metric=kcal`：points 每天 `{day, value: 缺口或 null, intake, burn, complete}`；
  summary：`avg_intake`、`avg_burn`、`avg_deficit`、`theoretical_kg`（只算完整天）、`missing_days`
- `/api/trends?metric=weight`：points 每天 `{day, value: 称重值或 null, trend}`；summary：`current_trend`、`change_kg`、`weekly_rate_kg`
- 前端：饮食页（按样稿：今日热量、各餐记录、添加/修改/删除、常用食物一键添加、记录体重、"这天没记全"开关）、
  今日页热量环和热量卡片、趋势页热量缺口和体重图表、"我的"页目标设置（目标体重、每周减重速度）
- web 验收标准中原来移到本规格的 kcal、weight 两项，在本 PR 一并验收

## 规格缺口决议（2026-11-21，Tester 提出，Lead 决定）
1. 本期不提供修改常用食物的接口；需要改时删除后重新添加（已有记录是快照，不受影响）
2. "最近 14 天平均消耗"= 今天之前的 14 天（D−14 … D−1），没有消耗数据的天不计入
3. 安全下限按 profile.sex 判断，不区分大小写：`FEMALE` 用 1200；其他（`MALE`、None、未知）用 1500（取较高的下限更安全）。
   结果正好等于下限时 floor_applied = False
4. kcal 趋势汇总中的 `avg_burn` 是区间内所有有消耗数据的天（不只是完整天）；`avg_intake`、`avg_deficit`、`theoretical_kg` 只算完整天
5. **今天不计入汇总和校准**：今天还没结束，即使有记录也视为不完整——kcal 趋势的 points 里今天 `complete=false`，
   不计入 avg_intake / avg_deficit / theoretical_kg / missing_days；校准窗口本来就到昨天为止
6. PATCH 只改 servings（不传 kcal）时，kcal 按比例换算：新 kcal = 原 kcal ÷ 原份数 × 新份数；同时传了 kcal 则用传入值
7. 当天不完整时 `deficit_kcal` 为 null
8. `energy.meals` = `{breakfast|lunch|dinner|snack: {kcal, count}}`，四个键都存在，没有记录时 `{kcal: 0, count: 0}`
9. 取值范围：kcal 0–10000；servings 0.1–10；weight_kg 20–300；body_fat_pct 1–70；target_kg 20–300 或 null；
   weekly_rate_kg 0–1.0；PATCH 不能修改 day；修改、删除同样只允许 7 天内（含今天）的记录，超出返回 422
10. `save_as_item` 创建的常用食物 use_count = 1（这次就算用过一次）
11. kcal 趋势中漏记天的 `intake`：有记录时为实际记录的合计（可能不全），没有任何记录时为 null
12. `/api/today` 和 `/api/food` 的 `energy.complete` 表示这一天的记录状态（有记录且没标记"没记全"），今天也照此计算；
    今天的消耗和缺口只到当前时间，界面上标注"截至目前"。只有 kcal 趋势的汇总和校准把今天排除在外（决议 5）

## 审查修复第 1 轮（2026-11-21，Codex 审查 PR #14，Lead 决定）
1. **修改已有记录**：饮食页每条记录可以点开编辑，修改餐别、份数、卡路里（调用 PATCH /api/food/log/{id}）；
   从常用食物添加时使用表单里当前选择的份数（不再固定 1 份）
2. **校准除以 0**：校准区间内 Garmin 平均消耗 ≤ 0 时不启用校准，返回 `(1.0, "calibration_no_burn")`，页面正常显示；
   建议摄入在 14 天平均消耗 ≤ 0 时视为没有消耗数据（suggested_kcal 为 null）

## 验收标准
- [ ] 记录一餐后，/api/food 和 /api/today 的汇总立即更新；修改、删除同样生效
- [ ] 从常用食物添加时带出卡路里，份数可改；use_count 增加；常用食物按 use_count 排序
- [ ] 修改常用食物不影响已有的 food_log（卡路里是快照）
- [ ] 只能补记过去 7 天内（含今天）的记录，更早或未来日期返回 422
- [ ] 没有记录的天、标记"没记全"的天，不参与缺口、理论减重和校准
- [ ] 体重：每天取本地时间最早的一次；Garmin 和手动同一时刻时以手动为准
- [ ] 趋势线：单日 ±1.5 kg 的波动让趋势线变化 ≤ 0.4 kg（α = 0.25）
- [ ] 校准：最长连续完整区间 < 14 天时 k = 1 并返回原因；k 限制在 0.80–1.20
- [ ] 校准：摄入、消耗、体重变化来自同一段连续区间。数值用例：真实日均消耗 2500、Garmin 消耗 2500、
      每天摄入 2000、体重按 500/7700 kg/天下降，28 天中第 8–14 天漏记 → 使用第 15–28 天（14 天）的区间，k = 1.00 ± 0.02
- [ ] 校准：28 天全部完整时，区间从窗口第一天开始，体重变化使用 trend_kg[0]（窗口前一天）作为起点，同样的数据 k = 1.00 ± 0.02；
      trend_kg 长度不是 intakes 长度 + 1 时抛 ValueError
- [ ] 建议摄入：低于安全下限时返回下限，并标记触发了下限；女 1200、男 1500
- [ ] 热量环：摄入 ≤ 建议时为绿色状态，> 建议时为红色状态（API 返回 status 字段）
- [ ] ingest 的 rebuild、范围删除不会改动 food_log、food_item、food_day、manual_weigh_in
- [ ] 隔离：用户 A 不能读写用户 B 的饮食、常用食物、体重和目标（逐个接口验证，改别人的 ID 返回 404）
- [ ] 所有 metrics/energy.py 的函数在 docstring 写明公式

5. 每周目标减重速度默认 0.5 kg，可在"我的"里修改
6. 份数提供 0.5 / 1 / 1.5 / 2 四档快捷选择，也可以自定义输入（0.1–10）
