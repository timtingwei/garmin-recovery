# 规格：体重趋势、每周速度、预计达成修正与手动体重管理（weight-fix）

- 状态：已审核（2026-12-21，开放问题 1–6 均按建议）
- 分支：feat/weight-fix
- 来源：2026-12-21 家人账号诊断（`scripts/weight_check.py`，PR #53）。只记结论，不记具体数值：
  1. 一条误填的手动体重（比前后高约 2 kg）把趋势线抬高，页面显示"体重在上升"，而实际每次称都在变轻
  2. 趋势线只在称重日移动 25%，隔天称时滞后约 6 天，趋势比最新称重高 1 kg 以上
  3. 体重页"每周速度"用区间变化 ÷ 窗口总天数：开始称重不到窗口长度时被严重低估（显示值不到实际的 1/3）
  4. 预计达成：deficit-streak 改用公式基础代谢后，该账号的公式值比 Garmin 值低约 25%，预计天数变为原来的 3 倍左右
- 依赖：nutrition-weight、deficit-health、deficit-streak（均已合并）
- 推翻的旧决定：2026-12-19"手动体重的修改/删除功能暂不做"——用户 2026-12-21 决定要做

## 目标
1. 手动体重填错了能在网页上改、删
2. 趋势线、每周速度如实反映称重变化，不因称重间隔和窗口长度失真
3. 预计达成给出一个参照（按实际称重速度），基础代谢两种口径差太多时提示用户检查资料
4. 预计达成对最近的努力反应更快（加权平均），并且每天给出"今天减脂多少、目标近了几天"的即时反馈

## 非目标
- 不改 Garmin 来源的称重（在 Garmin Connect 里改，下次同步生效），网页上只读展示
- 不自动剔除可疑称重（只标记、提示，由人决定改或删）
- 不改校准系数 k 的算法和 0.80–1.20 的范围（见开放问题 3）
- 不改 ETA 的热量缺口口径（k × S' − 摄入）和 7700 kcal/kg 换算；只把"30 天等权平均"改成加权平均（第 6 节）

## 1. 手动体重的查看、修改、删除

### 接口
```
GET    /api/weight?days=60          # 最近 days 天（1–365，默认 60）所有称重，时间倒序
  → {"items": [{"id": int | null, "source": "manual" | "garmin", "ts_utc": str,
                "weight_kg": float, "body_fat_pct": float | null,
                "used": bool,       # 是否是当天被选用的那条（与 daily_weights 规则一致）
                "suspect": bool}]}  # 见第 3 节
PATCH  /api/weight/{id}  {"weight_kg"?: float, "body_fat_pct"?: float | null, "time"?: datetime}
  → 200 更新后的条目；校验规则与 POST /api/weight 相同（20–300 kg，time 必须带时区）
DELETE /api/weight/{id}  → 204
```
- `id` 只对手动称重有值；Garmin 称重 `id` 为 null，不能改删
- PATCH/DELETE 的 id 不属于当前账号或不存在 → 404（不泄露其他账号的数据）
- PATCH 不带任何字段 → 422
- NutritionStore 增加 `update_weight(account_id, id, ...)`、`delete_weight(account_id, id)`，SQL 必须带 account_id

### 页面（饮食页"记录体重"卡片下方）
- "最近称重"列表：显示最近 14 天，每条：日期时间、体重、来源标签（手动 / Garmin）、可疑标记
- 手动的条目有"改""删"按钮；删除前确认（"删除 12月9日 08:30 的 xx.x kg？"）
- 改、删之后刷新列表和今日页、趋势页用到的数据
- 可疑条目显示提示："这次和趋势相差 x.x kg，是不是填错了？"

## 2. 趋势线（metrics/energy.py `ema`）
改为按间隔天数修正的指数平均：
```
trend_0 = 第一次称重
trend_i = trend_{i−1} + α_i × (w_i − trend_{i−1})
α_i = 1 − (1 − α)^Δd_i，Δd_i = 本次与上一次称重相隔的天数（≥ 1），α = 0.25
```
- 每天都称时与现在完全相同（Δd = 1）；隔 n 天称一次时，相当于中间每天都"看到"了这次的读数，滞后按天数计而不是按称重次数计
- 没有称重的天沿用前一天的趋势值（不变）
- 函数签名改为 `ema(values: Sequence[float | None], alpha: float = 0.25)`，values 仍按天对齐，Δd 由 None 的个数推出；docstring 写明公式和参考（指数平滑；The Hacker's Diet 的体重趋势线思路）
- 所有用到趋势的地方（体重页、ETA 剩余、校准 k、公式基础代谢的体重）自动跟着变

## 3. 可疑称重
- 某天被选用的称重 w 与**前一天的趋势值**相差 ≥ 2.0 kg → `suspect = true`（第一次称重不判断）
- 只标记，仍计入趋势（非目标：不自动剔除）
- 当天未被选用的称重 `suspect = false`

## 4. 每周速度（report/energy.py `weight_trend`）
```
weekly_rate_kg = 窗口内被选用称重对日期的最小二乘斜率 × 7
change_kg      = 窗口最后一天的趋势 − 窗口内第一次称重那天的趋势
```
- 窗口内称重少于 2 次，或首末称重相隔 < 4 天 → `weekly_rate_kg = None`
- 窗口内没有称重 → `change_kg = None`
- 新增 `summary.span_days`（首末称重相隔天数）、`summary.latest_kg`（窗口内最后一次称重），页面在"每周速度"下注明"按 n 天内 m 次称重"

## 5. 预计达成补充
`weight_progress` / `eta` 返回值增加：
```
"latest_kg":        最近一次被选用的称重（无则 null）
"weight_rate_kg":   最近 28 天被选用称重的回归斜率 × 7（规则同第 4 节；无法计算为 null）
"weight_eta_days":  weight_rate_kg < 0 且有目标时 = ceil((latest_kg − 目标) ÷ (−weight_rate_kg / 7))；否则 null
"bmr_gap_pct":      最近 14 天（有公式值和 Garmin 值的日子）平均 (F − b_ref) ÷ b_ref × 100，四舍五入取整；无法计算为 null
```
- 主数字（`days`、`eta`）的平均缺口按第 6 节改为加权平均，其余口径不变
- 今日页/趋势页的减重进度卡片：主数字下方加一行"按最近称重速度：约 n 天（前几周含较多水分，通常偏快）"；`weight_eta_days` 为 null 时不显示
- `|bmr_gap_pct| ≥ 15` 时卡片显示提示："Garmin 估算的基础代谢和公式相差 x%，请检查 Garmin Connect 个人资料里的体重、身高是否正确"

## 6. 预计达成：加权平均缺口与每日反馈（2026-12-21 用户决定）
### 6.1 加权平均缺口（替换 `eta` 里的等权平均）
```
窗口：今天之前 30 天（不含今天），只取记录完整且有消耗数据的日子（与现在相同）
权重：w(d) = 0.5 ^ (age / 7)，age = today − d（天，昨天 age = 1）
A = Σ w(d) × 缺口(d) ÷ Σ w(d)
```
- 半衰期 7 天：30 天都完整时，最近 7 天的权重合计约占 53%
- `complete_days < 7` 时仍为 insufficient_days（规则不变）
- `avg_deficit` 字段返回 A；`eta_trend`、`weight_progress.history`、`delta_vs_yesterday` 都用同一个 A
- 常量 `ETA_HALF_LIFE_DAYS = 7` 放在 report/energy.py，docstring 写明公式

### 6.2 每日反馈
`energy_day` 增加（只对"今天"计算，过去的日子为 null）：
```
"fat_g_today":       round(deficit_today ÷ 7.7)              # 7700 kcal/kg → 7.7 kcal/g
"eta_gain_days":     round(deficit_today ÷ A, 1)              # 今天的缺口相当于几天的平均进度
```
- `deficit_today`（预计缺口 = P − 已吃，已有字段）为 null 或 ≤ 0 → 两个字段都为 null
- A 为 null 或 ≤ 0 → `eta_gain_days` 为 null，`fat_g_today` 照常
- 今日页缺口卡片：两个字段都有值时显示"按现在吃的，今天 ≈ 减脂 {fat_g_today} 克，让目标近了 {eta_gain_days} 天"；只有 `fat_g_today` 时只显示前半句；都为 null 时不显示（不显示负数，不出现批评性文案）

## 验收标准（每条都必须可测试）
### 手动体重管理
- [ ] GET /api/weight 返回手动和 Garmin 称重，时间倒序；手动有 id，Garmin 的 id 为 null
- [ ] `used` 与 `daily_weights` 选用规则一致（当天本地时间最早一条；同一时刻手动优先）
- [ ] days 超出 1–365 → 422
- [ ] PATCH 修改体重/时间后，GET 和体重趋势都使用新值；time 不带时区 → 422；体重超范围 → 422；空 body → 422
- [ ] DELETE 后该条不再出现，趋势、每周速度、ETA 都按删除后的数据计算
- [ ] 用另一个账号的 id 做 PATCH/DELETE → 404，且对方数据不变
- [ ] 未登录 → 401
- [ ] 页面：手动条目有改/删按钮，Garmin 条目没有；删除需要确认

### 趋势线
- [ ] 每天称重时结果与旧 `ema` 完全相同
- [ ] 隔 2 天称一次：第二次称重后 α_i = 1 − 0.75² = 0.4375
- [ ] 线性下降、隔一天称一次、共 10 次称重的序列：第 10 次后新趋势与最新称重之差小于旧算法的一半
- [ ] 第一次称重之前为 None；没称重的天沿用前值

### 可疑称重
- [ ] 与前一天趋势相差 2.0 kg → suspect；1.9 kg → 不是
- [ ] 第一次称重不标记；未被选用的条目不标记
- [ ] 可疑称重仍计入趋势

### 每周速度
- [ ] 30 天窗口、只有最近 12 天有称重且线性下降 1 kg/周 → weekly_rate_kg ≈ −1.0（误差 0.01 内），不随窗口长度变化
- [ ] 窗口内 1 次称重 / 首末相隔 3 天 → None
- [ ] change_kg 从窗口内第一次称重那天的趋势算起
- [ ] span_days、latest_kg 正确

### 预计达成
- [ ] 主 `days` = ceil((趋势 − 目标) × 7700 ÷ A)，A 为 6.1 的加权平均
- [ ] 加权平均：30 天缺口全部相同时 A 等于该值；只有昨天缺口不同时，A 偏向昨天的幅度 = w(1) ÷ Σw
- [ ] 同样一天"吃超"，加权平均下预计天数的增加小于 7 天等权平均、大于 30 天等权平均
- [ ] 不完整或没有消耗数据的日子不计入分子也不计入分母
- [ ] complete_days < 7 → insufficient_days；history、delta_vs_yesterday 用同一个 A
- [ ] weight_rate_kg、weight_eta_days 按定义计算；速度 ≥ 0 或无目标或已达成 → weight_eta_days = null
- [ ] bmr_gap_pct 按定义计算；缺资料（公式不可算）的日子不计入
- [ ] |bmr_gap_pct| ≥ 15 时页面显示检查资料提示，< 15 不显示

### 每日反馈
- [ ] 今天预计缺口 770 → fat_g_today = 100；A = 385 → eta_gain_days = 2.0
- [ ] 预计缺口为 null / 0 / 负数 → 两个字段都为 null
- [ ] A 为 null 或 ≤ 0 → eta_gain_days 为 null，fat_g_today 照常
- [ ] 过去的日子两个字段都为 null
- [ ] 今日页按 6.2 的三种情况显示或不显示，不出现负数

### 边界
- [ ] 没有任何称重的账号：各新字段为 null，接口不报错
- [ ] 多账号：所有新查询都按 account_id 过滤，两个账号的称重互不影响
- [ ] 时区：按账号时区划分"当天"

## 澄清（2026-12-21，Lead，写测试时发现）
1. `NutritionStore.update_weight(account_id, weight_id, *, weight_kg=..., body_fat_pct=..., ts_utc=...)`：关键字参数，未传的字段不改；id 不存在或不属于该账号 → `KeyError`（与 NutritionStore 其他方法一致）。`delete_weight(account_id, weight_id)` 同样规则
2. "最近 N 天"一律包含今天（账号本地日期）：`GET /api/weight?days=N` 为 [today − N + 1, today]；`weight_rate_kg` 的 28 天为 [today − 27, today]；`bmr_gap_pct` 的 14 天为今天之前 14 天 [today − 14, today − 1]（今天的 Garmin bmr 不完整）
3. 只有 1 次称重时 `span_days = 0`
4. "已达成"（weight_eta_days 为 null）按 `latest_kg ≤ 目标` 判断
5. `bmr_gap_pct` 的 Garmin 值用 b_ref（当天之前 14 天 Garmin bmr 中位数，沿用 deficit-streak 定义）

## 涉及文件
- src/garmin_recovery/metrics/energy.py（ema）
- src/garmin_recovery/report/energy.py（weight_trend、eta、weight_progress、可疑标记）
- src/garmin_recovery/nutrition/store.py（update_weight、delete_weight）
- src/garmin_recovery/web/app.py（GET/PATCH/DELETE /api/weight）
- src/garmin_recovery/web/static/：api.js、app.js、pages/food.js、pages/today.js、pages/trend.js
- tests/：新建 test_weight_fix.py；旧测试里依赖旧 ema 或旧 weekly_rate 定义的断言属于规格变化，由 Tester 按新定义调整并在 PR 里列出

## 开放问题（2026-12-21 已决定：全部按建议；第 3、4 条为后续复查项，不在本规格实现）
1. **可疑阈值**：本规格用"与前一天趋势相差 ≥ 2.0 kg"。减重初期每周掉 1–2 kg、隔几天称一次也可能接近 2 kg。建议 2.0 kg，之后按实际误报再调。
2. **趋势算法**：本规格用"按间隔天数修正的指数平均"（改动小，每天称的人结果不变）。另一种是对最近 N 天做回归，滞后更小但对单次异常更敏感。建议按本规格。
3. **校准范围**：家人账号的 Garmin 值和公式值差约 25%。如果事后证明实际消耗接近 Garmin 值，k 的上限 1.20 不够补齐。建议本规格不改，等她连续完整记录满 4 周、校准启用后，用诊断脚本复查再决定。
4. **基础代谢口径**：Garmin 值偏高的原因还在核对（Garmin Connect 个人资料里的体重是否正确）。如果确认是 Garmin 资料错了，主口径保持公式不变；Garmin 资料体重偏高时 Garmin 的活动消耗也可能偏高，是否需要处理待核对后再定。
5. **半衰期**：本规格用 7 天（最近 7 天约占一半权重）。更短（如 5 天）反应更快但吃超一天的推后也更大；更长（如 10 天）更稳。建议 7 天，用一段时间后按感受再调。
6. **每日反馈的口径**：本规格只对"今天"显示，用的是预计缺口（按现在吃的，到今天结束），晚上补记饮食后数字会变。也可以改成只在第二天显示"昨天减脂 xx 克"（数字确定但不够即时）。建议按本规格（即时）。
