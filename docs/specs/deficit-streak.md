# 规格：消耗口径修正、缺口卡片统一、连续达成、缺口月历、HRV 进度（deficit-streak）

- 状态：开发中（PR A 后端已完成 2026-12-20，PR #45；PR B 界面未开始）
- 分支：feat/deficit-streak
- 来源：2026-12-19 用户反馈（家人账号某天同时显示"还可以吃 X"和"缺口还差 Y，少吃 Y"；没运动正常吃也有缺口；戴了半个月没有恢复分），与 Lead 讨论，并用 NAS 上的只读诊断确认原因
- 拆成两个 PR：**A** 后端（第 0–2 节 + HRV 计数），**B** 界面与算法说明（第 3–4 节）
- 相关：同步时重拉不完整日子见 docs/specs/ingest-refetch.md（另一个功能，互不依赖）
- 依赖：deficit-health（已合并，PR #29 #31）、nutrition-weight（已合并）
- 样稿：docs/design/deficit-streak-demo.html（界面以此为准；只画了新增和改动的卡片，今日页其他卡片不变）
- 取代：deficit-health.md 中"建议摄入"、"预计全天消耗"、"吃回比例"的公式（本规格合并后，deficit-health.md 加一行"已被 deficit-streak.md 取代的部分"说明）

## 目标
1. **一个口径**：今日卡片只回答"还可以吃多少（或超出多少）"和"按现在吃的，今天结束时缺口多少"。两个数基于同一个"预计全天消耗"，不再自相矛盾
2. 吃超了或完成不了目标时才给步行建议
3. 今日页显示**连续达成天数**，带一些情绪价值（徽章、鼓励文案、达成动画）
4. 趋势页新增**缺口月历**：一个月里哪几天达到缺口目标
5. **消耗口径修正**：基础代谢用公式估算，不用 Garmin 的；手表没数据或只有半天数据的日子不当作真实消耗
6. 恢复分基线建立中时显示进度（已有几晚 / 14 晚）
7. 算法说明页同步更新

## 非目标
- 不改校准系数 k 的算法（输入的消耗换成 0.3 的 S'，公式本身不变）
- 不改预计达成天数（ETA）的平均缺口公式（运动 100% 计入，预测体重的实际变化；与月历的缺口口径有小差异，已接受）。输入的消耗同样换成 S'
- **修改/删除手动体重暂不做**（2026-12-19 用户决定；填错的是 Garmin 同步来的 12-02 那条，由用户在 Garmin Connect 删除后补拉）
- 不改恢复分算法（基线仍需 14 晚）
- 同步重拉不完整日子（另见 ingest-refetch.md）

## 已决定的问题（2026-12-19 用户确认）
- 统一用"今天的预计全天消耗"作为基准；活动比平时少的日子，可吃量相应减少
- 吃回比例保留，并且**双向生效**：运动比平时多，按比例加；比平时少，也只按比例扣
- 连续天数只算到昨天；今天达成后再加 1
- 月历放在趋势页；连续达成放在今日页
- 今天的达成由用户点"今天吃完了"确认，不做打卡表和补卡；过去的日子全自动判断（见 3.2）
- 基础代谢用公式估算，不用 Garmin 的；手表没数据（步数为空）的日子不算消耗数据；HRV 基线建立中显示进度
- ETA 不改；没记全的日子中断连续；手表没同步（P 为 None）但饮食记全的日子跳过（不中断也不累计）；"接近达标"阈值 70%；样稿放进 docs/design/

---

## 0. 消耗口径修正（PR A）

### 0.1 诊断结论（2026-12-19，家人账号，NAS 上只读诊断；具体数值不入库）
- Garmin 给出的基础代谢每天固定，且比按其资料用 Mifflin-St Jeor / Harris-Benedict 算出的高约 30%，使每天的消耗和缺口多算 400–500 kcal
- 有一天步数为空、活动消耗 0、全天消耗正好等于基础代谢：手表当天数据没传上来，Garmin 只填了基础代谢，系统却据此算出了较大的缺口
- 有两天 Garmin 基础代谢只有正常值的 55–65%：只拿到了半天的数据，手表后来补传了也没重拉（见 ingest-refetch.md）

### 0.2 公式基础代谢 F（metrics/energy.py 纯函数）
```
Mifflin-St Jeor（kcal/天）：
  女        F = 10 × 体重kg + 6.25 × 身高cm − 5 × 年龄 − 161
  男        F = 10 × 体重kg + 6.25 × 身高cm − 5 × 年龄 + 5
  其他/未知 F = 10 × 体重kg + 6.25 × 身高cm − 5 × 年龄 − 78     （男女的平均）
体重 = 当天的趋势体重（EMA，只用当天及之前的称重）
年龄 = 当天的年份 − 出生年份
```
- 参考：Mifflin MD et al. (1990) A new predictive equation for resting energy expenditure in healthy individuals. Am J Clin Nutr 51:241–247
- 体重、身高、出生年份任一缺失 → 退回用 Garmin 的基础代谢，`bmr_source = "garmin"`；否则 `"formula"`

### 0.3 当天完整度 f 与修正后消耗 S'
```
参考全天 Garmin 基础代谢 b_ref = 当天之前 14 天里"步数不为空"的日子的 Garmin bmr_kcal 中位数（没有这样的日子时用当天的值）
完整度 f = min(1, 当天 Garmin bmr_kcal ÷ b_ref)
修正后全天消耗 S' = Garmin 活动消耗 active_kcal + F × f
```
- **过去的日子**：步数为空，或 bmr_kcal / active_kcal 为空，或 f < 0.9 → **没有消耗数据**（S' = None）
- **今天**：步数为空 → S' = None；否则按公式计算（今天本来就只有部分数据，f < 1 是正常的）
- 用 Garmin 的 bmr 只是为了判断"这一天记录到了几成"，不再把它当作消耗
- 以后所有用到"全天消耗"的地方都改用 S'：1.1 的 B 和 S、校准系数 k、ETA 的平均缺口、kcal 趋势图、月历

### 0.4 实现约定
```python
def bmr_mifflin(weight_kg: float | None, height_cm: float | None, age: int | None,
                sex: str | None) -> float | None      # 任一缺失 → None；sex 不区分大小写
def day_fraction(garmin_bmr: float | None, ref_bmr: float | None) -> float | None
                                                       # 任一为 None 或 ref ≤ 0 → None；否则 min(1, bmr ÷ ref)
def adjusted_burn(active_kcal: float | None, steps: int | None, bmr: float | None,
                  fraction: float | None, *, is_today: bool) -> float | None
                                                       # 按 0.3；bmr 为调用方选好的 F 或 Garmin 值
```
- report 层负责取趋势体重、资料、b_ref，并决定 bmr 用 F 还是 Garmin 值
- `/api/today` 的 `energy` 增加 `bmr_kcal`（当天使用的基础代谢，整数）和 `bmr_source`（`formula` / `garmin`）

### 0.5 HRV 基线进度
- `daily_summary` 的恢复分在 `reason = baseline_building` 时增加 `hrv_nights`：当天之前 30 天里有效 HRV（> 0）的晚数；其他情况也返回该字段（便于显示）
- 界面文案改为："个人基线建立中：已有 {hrv_nights} / 14 晚 HRV。睡觉时戴着手表，满 14 晚后显示恢复分"
- `hrv_nights` 的计算放在 report 层（与 recovery() 用同一个 30 天窗口）

## 1. 统一口径（metrics/energy.py 纯函数）

### 1.1 名词
| 符号 | 含义 |
|---|---|
| D | 目标缺口 = 每周减重目标 × 7700 ÷ 7（不变） |
| B | 过去 14 天（不含当天）有消耗数据（S' 不为 None）的日子的 S' 平均 |
| Ē | 同样这些日子每天运动消耗合计的平均（不变） |
| E | 当天运动消耗合计（activity.kcal，None 当 0） |
| k | 当天的校准系数（不变） |
| r | 吃回比例 ÷ 100（0 / 0.25 / 0.5 / 0.75 / 1） |
| S | 当天修正后全天消耗 S'（见 0.3；今天是截至目前的消耗） |

### 1.2 公式
```
非运动消耗 N：
  今天        N = k × max(B − Ē, S − E)        （S 为 None 时只用 B − Ē）
  过去的日子  N = k × (S − E)
计入的运动 X = Ē + r × (E − Ē)                  （r=1 → E；r=0 → Ē；E、Ē ≥ 0 所以 X ≥ 0）
预计全天消耗 P = N + X
今日可吃额度 = max(安全下限, round(P − D))       （女 1200 / 其他 1500，不变）
还可以吃     = 额度 − 已吃                       （负数 = 超出）
预计缺口     = P − 已吃                          （正数 = 有缺口）
```
- 例（Ē = 200，E = 0，r = 0.5）：旧的"建议摄入"假设当天和平时一样运动；新公式里没做的平时运动按一半扣掉，额度比旧版低约 100。"还可以吃"和"还差"不会再同时出现
- 过去 14 天没有消耗数据（B、Ē 无法计算）时：今天 N = k × S（S 也没有时 P 为 None）；X = E；过去的日子不受影响
- 过去的日子 S 为 None 时 P 为 None，额度、还可以吃、预计缺口都为 None
- 安全下限触发时，还可以吃按额度计算，预计缺口仍按 P 计算（此时目标缺口不可能达成，界面显示"已按安全下限"）

### 1.3 步行建议
- 只在**还可以吃 < 0** 时给出：步数、分钟 = `walk_equivalent(−还可以吃, 每步消耗)`（函数不变）
- 还可以吃 ≥ 0 时，步数和分钟为 0

### 1.4 达标（过去的日子）
某天"达标" ⇔ 该天**记录完整**（有饮食记录且没有标"没记全"）、P 不为 None、且 预计缺口 ≥ D。

### 1.5 实现约定
```python
# garmin_recovery/metrics/energy.py
def projected_burn(burn_so_far: float | None, avg_burn: float | None, avg_exercise: float | None,
                   exercise_today: float, k: float, eat_back_pct: int, *, is_today: bool) -> float | None
    # 按 1.2 计算 P；avg_burn 或 avg_exercise 为 None 时按"没有 14 天消耗数据"处理
def daily_budget(projected: float | None, weekly_rate_kg: float, sex: str | None) -> tuple[int | None, bool]
    # (额度, 是否触发安全下限)；projected 为 None → (None, False)
def deficit_met(projected: float | None, intake: float | None, complete: bool, weekly_rate_kg: float) -> bool
def streak(met: Sequence[bool | None]) -> int
    # 从序列末尾往前数连续 True 的个数（序列按日期升序，最后一项为昨天）；
    # None = 跳过（不中断也不累计），False 中断
def best_streak(met: Sequence[bool | None]) -> int
```
- 原有的 `suggested_intake` 保留给旧调用方，但 report 层改用 `daily_budget`；`projected_burn` 签名变化，测试需更新（Tester 按本规格重写对应测试，不算"为通过改断言"）
- 所有公式写进 docstring

## 2. 接口变化

### 2.1 `/api/today` 的 `energy`
| 字段 | 新含义 |
|---|---|
| `projected_burn` | 1.2 的 P |
| `suggested_kcal` | 今日可吃额度（字段名不变，含义变为 1.2 的额度） |
| `remaining_kcal` | 还可以吃（负数 = 超出） |
| `deficit_today` | 预计缺口 = P − 已吃 |
| `remaining_deficit` | **保留**，= max(0, D − 预计缺口)，前端不再显示 |
| `extra_exercise_kcal` | E − Ē（可为负；Ē 为 None 时 None） |
| `eat_back_kcal` | r × (E − Ē)（可为负） |
| `steps_equiv` / `walk_minutes` | 按 1.3，只在超出时非 0 |
| **新增** `streak` | `{current, yesterday_met, best}`，见 3.2（今天是否达成由前端判断，不在接口里） |

### 2.2 新增 `GET /api/deficit/calendar?month=YYYY-MM`
- 返回 `{month, target_deficit, days: [...], summary: {...}}`
- `days`：该月每天一项 `{day, status, intake, projected_burn, deficit}`
  - `status`：`met`（达标）/ `near`（记录完整，预计缺口 ≥ 0.7 × D 但 < D）/ `missed`（记录完整，< 0.7 × D）/ `incomplete`（没有饮食记录或标了没记全）/ `no_data`（记录完整但 P 为 None）/ `today` / `future`
  - `today`、`future` 的 `intake`、`projected_burn`、`deficit` 为 None；`incomplete` 的 `deficit` 为 None
- `summary`：`{met_days, complete_days, best_streak, total_deficit_kcal}`
  - `complete_days` = status ∈ {met, near, missed} 的天数；`best_streak` = 本月内最长连续 met；`total_deficit_kcal` = 这些完整日子的预计缺口之和
- `month` 缺省为账号时区的本月；格式错误 → 422；早于 2020-01 或晚于本月 → 422
- "今天"按账号时区

## 3. 界面（以样稿为准）

### 3.1 今日缺口卡片（今日页）与饮食页顶部
- 大字："还可以吃 X kcal"，或红色"超出 X kcal"
- 进度条："今天结束时预计缺口 a / 目标 D"（a ≥ D 绿色，否则黄色）
- 明细：已吃 / 预计全天消耗 / 今日可吃额度
- 提示：
  - 还可以吃 ≥ 0 且预计缺口 ≥ D：今天是"今天"时显示"照现在的节奏，剩下的控制在 X kcal 以内就能达成"；看过去的日子显示"当天达成"
  - 超出：显示"多走约 s 步（快走约 m 分钟）就能补回"，并附"走不完也不要紧，缺口 a 依然在帮你减重"（a > 0 时才附）
  - 安全下限触发：显示"已按安全下限 1200/1500"
- **删除**原来的"还差 b：少吃 b kcal 或多走…"和饮食页的"缺口还差"
- 第四个环（已吃 ÷ 额度）保留，数值跟随新额度

### 3.2 连续达成卡片（今日页，放在今日缺口卡片下面）
**接口给的（后端，以请求的那一天为"今天"）**
- `current` = 截至昨天的连续达标天数：从昨天往前数，按 1.4 达标算 +1；没记全、没有饮食记录、未达标 → 停止；记录完整但 P 为 None → 跳过（不中断也不累计）
- `yesterday_met` = 昨天是否达标（按 1.4）
- `best` = 今天之前 365 天里的最长连续（同样的跳过规则）

**"今天吃完了"按钮（前端）**
- 位置：今日缺口卡片底部，"记录饮食"按钮旁；只在看"今天"、今天有饮食记录、且没标"没记全"时显示
- 点击后在 localStorage 记 `{账号 id, 日期, 点击时的已吃 kcal 合计}`
- 之后已吃合计变化（又记了或删了吃的）→ 视为取消，按钮重新出现
- **今天达成（today_met）** = 今天已点"今天吃完了"（且未取消） 且 预计缺口 ≥ D
  - 达成：显示天数 = current + 1，撒花一次，文案见下
  - 未达成：显示"今天差 {D − 预计缺口}，明天继续"，天数不变，不撒花
- 不点也不影响任何计算：第二天后端按全天数据自动判断昨天
- localStorage 是每台设备各自的；换设备最多导致按钮重新出现或多撒一次花，不影响数据

**迟到的庆祝**
- 今天第一次打开今日页时，如果 `yesterday_met` 为 true、且本设备没有"昨天已庆祝"的记录 → 显示"昨天也达成了！连续 {current} 天 🔥"并撒花一次，然后记为已庆祝
- 昨天点了"今天吃完了"并当场庆祝过的，不再重复

**显示**
- 火焰图标 + 天数（today_met 时 current + 1，否则 current）
- 本周一到周日：达标 ✓ / 未达标 · / 没记全 虚线 / 今天 高亮（today_met 时打勾）
- 下一个徽章（3、7、14、30 天）的进度条；四个徽章，达到的点亮
- "历史最长"显示 max(best, 显示的天数)
- 鼓励文案（前端按状态选）：
  - 天数为 0 且 best > 0："上次连续 {best} 天，已经证明你做得到。今天达成就重新开始"
  - 天数为 0 且 best = 0："今天达成就是第 1 天"
  - today_met 且天数正好是 3/7/14/30："连续 {n} 天达成！解锁新徽章"
  - today_met 其他："今天也做到了，再坚持 {差几天} 天解锁「{下一个} 天」徽章"
  - 其他："今天达成就是连续第 {current+1} 天，加油！"
- 看过去的日子（`/api/today?date=X`）时，streak 以 X 为"今天"计算，不显示按钮、不撒花
- 没有设置每周减重目标时不显示该卡片（与缺口卡片一致）

### 3.3 缺口月历（趋势页）
- 顶部：‹ 年月 ›，可切换月份（不能晚于本月）
- 汇总三格：达标天数 `met_days / complete_days`、本月最长连续、累计缺口约 kg（total_deficit_kcal ÷ 7700，1 位小数）
- 日历格颜色：met 绿、near 浅绿、missed 灰、incomplete 和 no_data 虚线框、today 描边、future 淡色不可点
- 格子里小字显示当天预计缺口（incomplete 显示"没记全"）
- 点某天显示明细："缺口 a / 目标 D ✅ 达成" 或 "差 x"；incomplete："饮食没记全，不计入"
- 图例和一行说明："只统计饮食记全的日子"

## 4. 算法说明页
`static/algorithms.html`：
- 新增"基础代谢"一节：为什么不用 Garmin 的（不写任何人的真实数值，用虚构例子）、Mifflin-St Jeor 公式、完整度 f、哪些日子算没有消耗数据
- 改写"建议摄入"→"今日可吃额度"、"今日缺口"、"运动消耗吃回比例"三节为 1.2 的公式，附虚构例子
- 新增"连续达成与月历"一节：达标定义、连续天数从昨天往前数、今天达成后加 1、近似达标 70%、没记全的日子不计入
- `docs/algorithms.md` 的索引同步

---

## 澄清（2026-12-20，Lead，写测试时发现）
1. **退回 Garmin 基础代谢时**，S' = active_kcal + b_ref × f（即 bmr 代入 b_ref，等价于 active + min(当天 Garmin bmr, b_ref)）；此时 `energy.bmr_kcal` = round(b_ref)。公式模式下 `bmr_kcal` = round(F)
2. `energy.burn_kcal`（截至目前/全天消耗）和 kcal 趋势里的消耗都改为 S'（四舍五入取整；S' 为 None 时为 None），与"所有用到全天消耗的地方都改用 S'"一致
3. 没有 14 天消耗数据时，过去的日子 P = k × (S − E) + E（X = E）
4. Ē 为 None 时 `extra_exercise_kcal`、`eat_back_kcal` 为 None；P 为 None 时 `steps_equiv`、`walk_minutes` 为 0
5. steps = 0 不算"步数为空"；`deficit_met` 的 intake 为 None 时返回 False
6. 月历：`summary.best_streak` 用 `best_streak()` 同样的规则（no_data 跳过，incomplete / missed / near 中断）；`incomplete`、`no_data` 日子的 `intake` 为当天已记的总量（没有记录为 None），`projected_burn` 为 P（可为 None），`no_data` 的 `deficit` 为 None
7. 校准系数 k：S' 为 None 的日子整天不进入校准——在校准里视同"记录不完整"，会断开连续区间（摄入、天数、体重变化都不计入，不只是去掉消耗值）
8. 后端始终返回 `streak`；"未设目标不显示"由前端根据目标状态决定

## 验收标准

### 公式（纯函数）
- [ ] 今天：给定 B、Ē、E、S、k、r，P = k × max(B − Ē, S − E) + Ē + r × (E − Ē)，与手算一致
- [ ] 今天 S 为 None：P = k × (B − Ē) + Ē + r × (E − Ē)
- [ ] 过去的日子：P = k × (S − E) + Ē + r × (E − Ē)；S 为 None → P 为 None
- [ ] 没有 14 天消耗数据：今天 P = k × S + E；S 也为 None → None
- [ ] r = 1 时 X = E；r = 0 时 X = Ē；E < Ē 时 X < Ē（双向生效）
- [ ] 额度 = round(P − D)，低于安全下限时取下限并标记；P 为 None → (None, False)
- [ ] 还可以吃 + D = P − 已吃（未触发下限时恒成立；即"还可以吃"与"预计缺口"一致）
- [ ] 步行建议只在还可以吃 < 0 时非 0；kcal_per_step 缺失时用 0.04
- [ ] 回归用例（虚构数值）：Ē = 200、E = 0、r = 0.5、已吃接近旧建议摄入 → 显示超出，不同时出现"还可以吃"和"还差"

### 达标与连续
- [ ] 达标需要：记录完整 且 P 非 None 且 预计缺口 ≥ D；正好等于 D 算达标
- [ ] 标了"没记全"、没有饮食记录、P 为 None 的日子都不达标；没记全、没有饮食记录 → 中断连续；P 为 None 但记录完整 → 跳过（不中断也不累计）
- [ ] streak：[T, T, F, T, T] → 2；[T, None, T] → 2；全 F → 0；空序列 → 0
- [ ] best_streak 正确；best 不含今天
- [ ] current 不含今天；yesterday_met 与 1.4 一致（昨天 P 为 None 时为 false）
- [ ] `/api/today?date=X` 的 streak 以 X 为今天

### 月历接口
- [ ] 返回该月全部天数，status 取值正确（含 near 的 70% 边界、today、future）
- [ ] summary 的四个数与 days 一致
- [ ] month 格式错误 / 早于 2020-01 / 晚于本月 → 422；缺省为账号时区本月
- [ ] 跨时区：账号时区已是 1 号而 UTC 还是上月最后一天时，本月按账号时区

### 消耗口径修正（PR A）
- [ ] bmr_mifflin：女 80 kg、165 cm、35 岁 → 800 + 1031.25 − 175 − 161 = 1495.25；男 +5；未知 −78；任一缺失 → None
- [ ] day_fraction：bmr 1100、ref 2000 → 0.55；bmr ≥ ref → 1；ref 为 0 或 None → None
- [ ] 过去的日子：步数为空 → S' = None（回归用例：步数空、活动 0、bmr = ref → 没有消耗数据，不计入 B、k、ETA、月历）
- [ ] 过去的日子：f < 0.9 → None（半天数据的回归用例）；f = 0.9 → 有数据
- [ ] 今天：步数不为空时 S' = active + F × f，f < 0.9 也照常计算
- [ ] 资料缺身高或出生年份、或没有任何称重 → 用 Garmin 基础代谢，bmr_source = garmin
- [ ] 体重用当天的趋势体重，之后的称重不影响过去的日子
- [ ] b_ref 只用当天之前 14 天里步数不为空的日子，取中位数
- [ ] 校准系数 k、ETA、kcal 趋势、月历都改用 S'（给同一份数据，旧的 total_kcal 改变时结果不变，S' 改变时结果改变）
- [ ] hrv_nights = 当天之前 30 天里 HRV > 0 的晚数；12 晚时文案显示"已有 12 / 14 晚"

### 多账号与兼容
- [ ] 所有新字段、新接口只用本人数据
- [ ] 未设置减重目标的账号：energy 原有行为不报错，streak 不显示
- [ ] 原有 `/api/today` 字段都还在（含 remaining_deficit），类型不变

### 界面（Playwright 冒烟）
- [ ] 今日缺口卡片只显示"还可以吃"或"超出"之一，不再出现"还差…少吃…"
- [ ] 超出时出现步行建议，没超出时不出现
- [ ] 今日页有连续达成卡片，徽章按天数点亮
- [ ] 点"今天吃完了"：缺口够 → 天数 +1 并撒花；不够 → 显示差多少，天数不变
- [ ] 点完后再记一条饮食 → 按钮重新出现，天数回到 current
- [ ] yesterday_met 为 true 且未庆祝过 → 打开今日页出现迟到的庆祝，刷新后不再出现
- [ ] 看过去的日子时不显示"今天吃完了"按钮
- [ ] 趋势页有月历，能切换月份，点某天显示明细
- [ ] 恢复分基线建立中时显示"已有 N / 14 晚 HRV"
- [ ] 算法说明页包含新公式、"基础代谢"和"连续达成与月历"两节

## 涉及文件
- src/garmin_recovery/metrics/energy.py
- src/garmin_recovery/report/energy.py（新增 calendar、streak 组装）
- src/garmin_recovery/report/daily.py（hrv_nights）
- src/garmin_recovery/web/app.py
- src/garmin_recovery/web/static/pages/today.js、pages/food.js、pages/trend.js（或对应文件）、util.js、app.css、api.js
- src/garmin_recovery/web/static/algorithms.html、docs/algorithms.md
- docs/specs/deficit-health.md（加取代说明）
- tests/test_energy*.py、tests/test_report*.py、tests/test_web*.py、新增月历接口测试；fixture 用脱敏数值

## 开放问题
（无）

## 已决定（2026-12-19 审核时用户确认）
1. "只拿到半天数据"先按"Garmin 基础代谢 ÷ 最近 14 天中位数 < 0.9"判断。Implementer 先在脱敏原始样例里确认有没有记录时长之类更准的字段；有的话在 PR 里提出，由 Lead 改规格
2. 公式基础代谢对所有账号生效，不做开关
