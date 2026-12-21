# 规格：体重趋势、每周速度、预计达成修正与手动体重管理（weight-fix）

- 状态：草稿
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

## 非目标
- 不改 Garmin 来源的称重（在 Garmin Connect 里改，下次同步生效），网页上只读展示
- 不自动剔除可疑称重（只标记、提示，由人决定改或删）
- 不改校准系数 k 的算法和 0.80–1.20 的范围（见开放问题 3）
- 不改 ETA 的主公式（热量缺口口径），只增加参照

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
- 主数字（`days`、`eta`）口径不变
- 今日页/趋势页的减重进度卡片：主数字下方加一行"按最近称重速度：约 n 天（前几周含较多水分，通常偏快）"；`weight_eta_days` 为 null 时不显示
- `|bmr_gap_pct| ≥ 15` 时卡片显示提示："Garmin 估算的基础代谢和公式相差 x%，请检查 Garmin Connect 个人资料里的体重、身高是否正确"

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
- [ ] 主 `days` 与改动前公式一致（仅因趋势算法变化而变化）
- [ ] weight_rate_kg、weight_eta_days 按定义计算；速度 ≥ 0 或无目标或已达成 → weight_eta_days = null
- [ ] bmr_gap_pct 按定义计算；缺资料（公式不可算）的日子不计入
- [ ] |bmr_gap_pct| ≥ 15 时页面显示检查资料提示，< 15 不显示

### 边界
- [ ] 没有任何称重的账号：各新字段为 null，接口不报错
- [ ] 多账号：所有新查询都按 account_id 过滤，两个账号的称重互不影响
- [ ] 时区：按账号时区划分"当天"

## 涉及文件
- src/garmin_recovery/metrics/energy.py（ema）
- src/garmin_recovery/report/energy.py（weight_trend、eta、weight_progress、可疑标记）
- src/garmin_recovery/nutrition/store.py（update_weight、delete_weight）
- src/garmin_recovery/web/app.py（GET/PATCH/DELETE /api/weight）
- src/garmin_recovery/web/static/：api.js、app.js、pages/food.js、pages/today.js、pages/trend.js
- tests/：新建 test_weight_fix.py；旧测试里依赖旧 ema 或旧 weekly_rate 定义的断言属于规格变化，由 Tester 按新定义调整并在 PR 里列出

## 开放问题
1. **可疑阈值**：本规格用"与前一天趋势相差 ≥ 2.0 kg"。减重初期每周掉 1–2 kg、隔几天称一次也可能接近 2 kg。建议 2.0 kg，之后按实际误报再调。
2. **趋势算法**：本规格用"按间隔天数修正的指数平均"（改动小，每天称的人结果不变）。另一种是对最近 N 天做回归，滞后更小但对单次异常更敏感。建议按本规格。
3. **校准范围**：家人账号的 Garmin 值和公式值差约 25%。如果事后证明实际消耗接近 Garmin 值，k 的上限 1.20 不够补齐。建议本规格不改，等她连续完整记录满 4 周、校准启用后，用诊断脚本复查再决定。
4. **基础代谢口径**：Garmin 值偏高的原因还在核对（Garmin Connect 个人资料里的体重是否正确）。如果确认是 Garmin 资料错了，主口径保持公式不变；Garmin 资料体重偏高时 Garmin 的活动消耗也可能偏高，是否需要处理待核对后再定。
