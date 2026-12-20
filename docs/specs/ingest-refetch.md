# 规格：同步时重拉不完整的日子（ingest-refetch）

- 状态：已完成（2026-12-20，PR #44）
- 分支：feat/ingest-refetch
- 来源：2026-12-19 家人账号诊断：手表有时几天后才同步到手机，Garmin 那边补全了，但我们只重拉最近 3 天，于是留下了"半天数据"或"只有基础代谢"的日子（具体数值不入库）
- 依赖：ingest-garmin（已合并）；与 deficit-streak 互不依赖（deficit-streak 会把这些日子当作没有消耗数据，本规格让它们之后能被补全）

## 目标
同步时，除了总是重拉的最近 3 天，再把**最近 14 天里看起来不完整的日子**重拉一次，让手表晚同步的数据最终能进库。

## 非目标
- 不改限流、重试、认证逻辑
- 不重拉 14 天以前的日子（需要时手动 `garmin-recovery backfill`）

## 判断"不完整"
某天（账号本地日期）满足任一条件即为不完整：
1. 没有 `stats` 原始数据，或解析出的 `daily_stats.steps` 为空
2. `daily_stats.bmr_kcal` < 0.9 × 参考值（参考值 = 最近 14 天里步数不为空的日子的 bmr_kcal 中位数；没有这样的日子时不按此条判断）
3. 有 `stats` 但没有 `sleep` 原始数据，或 `daily_sleep` 没有这一天的记录（手表晚同步时睡眠也会缺）

## 接口定义
```python
# garmin_recovery/sync.py
REFETCH_DAYS = 14
def incomplete_days(store: Store, account_id: int, today: date) -> list[date]
    # [today − 13, today − 3] 里按上面规则判断为不完整的日子，升序
```
- `sync_account`：先照常同步 [start, today]，然后对 `incomplete_days` 返回的、且不在 [start, today] 内的日子逐天调用 `_fetch_day(day, skip_existing_before=None)`（每日数据全部重拉）
- activities / weigh_ins 的范围拉取改为从 min(start, today − 13) 开始，让晚到的运动和称重也能进库
- 每次同步最多重拉 11 天；限流等错误照常处理（遇到 `_Stop` 立即停止）
- `SyncResult.days_ok / days_failed` 把重拉的日子算进去
- 重拉同一天走原有的"先撤销旧行再写入"路径，不产生重复行

## 澄清（2026-12-20，Lead，写测试时发现）
1. **重拉只针对"已经同步过的时间段"**：候选窗口是 [max(today − 13, first_day), today − 3]，first_day = 本账号库里最早有 `daily_stats` 行的日期。账号库为空（第一次同步，`latest_day` 为 None）时不重拉；库里有原始数据但没有任何 `daily_stats` 行（first_day 为 None）时同样不重拉，范围拉取从 start 开始
2. **范围拉取同理**：库非空时 activities / weigh_ins 从 min(start, max(today − 13, first_day)) 开始；第一次同步仍从 start 开始（保证"新数据库行为不变"）
3. 条件 1 的"步数为空"指 `daily_stats` 没有这一天的行，或该行 `steps` 为 None；**steps = 0 不算空**（缺失 ≠ 0）
4. 条件 2 的参考值：[today − 13, today] 里 `steps` 和 `bmr_kcal` 都不为 None 的日子的 `bmr_kcal` 中位数（包含被判断的日子本身）；被判断的日子 `bmr_kcal` 为 None 时不按条件 2 判断
5. 重拉失败的日子和普通日子一样计入 `days_failed` 和 `failed_days`
6. 原有测试按新行为调整种子数据或范围断言属于规格变化，由 Tester 处理，测试原本的意图保持不变

## 验收标准
- [ ] 最近 14 天里步数为空的日子会被重拉；有完整数据的日子不重拉
- [ ] bmr_kcal 为参考值的 0.6 倍的日子会被重拉；0.9 倍不重拉
- [ ] 有 stats 但没有睡眠记录的日子会被重拉
- [ ] 最近 3 天照旧总是重拉，不会重复请求同一天
- [ ] 14 天以前的不完整日子不重拉
- [ ] 重拉后 Garmin 返回完整数据 → 库里该天的行被更新，没有重复行
- [ ] 重拉时遇到限流 → 按原有退避处理；认证失效 → 立即停止并记录错误
- [ ] 多账号：只判断、只重拉本账号的数据
- [ ] 范围拉取从 today − 13（或更早的 start）开始；晚到的运动记录能进库，没有重复行
- [ ] 新数据库（第一次同步）行为不变

## 涉及文件
- src/garmin_recovery/sync.py
- tests/test_sync*.py（用假的 DataSource 和脱敏数据）

## 开放问题
（无）

## 已决定（2026-12-19 审核时用户确认）
1. 保留"有 stats 但缺睡眠"这一条（不戴表睡觉的日子会被反复重拉，请求量可接受）
2. activities / weigh_ins 的范围拉取也从 today − 13 开始
