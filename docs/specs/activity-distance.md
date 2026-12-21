# 规格：运动记录补存距离（activity-distance）

- 状态：草稿
- 分支：feat/activity-distance
- Issue：#9
- 来源：docs/specs/web.md「规格缺口决议」第 1 条——详情接口已保留 `distance_m` 键但一直为 null
- 依赖：ingest-garmin、web（均已合并）

## 目标
把 Garmin 运动原始数据里的 `distance`（米）解析进 `activity` 表，已有数据自动补齐，
运动列表和详情接口返回真实距离，页面能显示出来。

## 非目标
- 不重新抓取 Garmin 数据（原始 JSON 里已经有 `distance`，只需重新解析）
- 不做配速、速度、海拔等其他字段
- 不改负荷（Strain）等指标算法
- 不处理 #4（范围型原始数据的历史版本）

## 接口定义
### ingest（parse.py）
```python
@dataclass(frozen=True)
class ActivityRow:
    ...                      # 原有字段不变
    distance_m: float | None # 新增，放在最后
```
- `parse_activities`：`distance_m = _float(a.get("distance"))`
  - 键缺失、为 null、不是数字 → `None`（缺失 ≠ 0）
  - 原值为 0（力量训练等无距离运动）→ 原样存 `0.0`（忠实于来源，显示层再处理）
  - 负数 → `None`（视为无效）

### storage（db.py）
- 新库：`CREATE TABLE activity` 增加列 `distance_m REAL`
- 旧库迁移：`Store` 打开时若 `activity` 表没有 `distance_m` 列，则
  1. `ALTER TABLE activity ADD COLUMN distance_m REAL`
  2. **只补距离**：按 `fetched_at` 升序遍历每个账号 `kind = "activities"` 的原始数据，
     用 `parse_activities` 解析，对已存在的行执行
     `UPDATE activity SET distance_m = ? WHERE account_id = ? AND id = ?`
     （后抓取的覆盖先抓取的，与 rebuild 规则一致；原始数据里有、表里没有的运动不插入）
  3. 以上在一个事务里完成；列已存在时什么都不做（迁移幂等）
- 现有的 `_migrate`（garmin_account 加列）逻辑不变，两个迁移互不影响
- 选择"只补距离"而非整表 rebuild：避免 #4 的已知限制被触发，也不需要用户在 NAS 上手动执行命令

### web（app.py / sport.js）
- `GET /api/activities`：每条 item 增加 `distance_m`
- `GET /api/activities/{id}`：`distance_m` 返回表中的值，不再固定为 null
- 运动页：
  - 详情页"距离"：`distance_m` 为 null **或 ≤ 0** 时显示"—"，否则显示 `x.xx km`
  - 列表行副标题在"xx 分钟"后追加" · x.xx km"；无距离（null 或 ≤ 0）时不追加

## 验收标准（每条都必须可测试）
### 解析
- [ ] fixture 中 `distance: 10000.0` 的运动解析出 `distance_m == 10000.0`
- [ ] `distance: 0` → `distance_m == 0.0`（不是 None）
- [ ] 缺少 `distance` 键 / `distance: null` / 非数字字符串 → `distance_m is None`
- [ ] `distance` 为负数 → `distance_m is None`
- [ ] 其他字段的解析结果与改动前完全一致

### 存储与迁移
- [ ] 新建数据库后 `activity` 表有 `distance_m` 列，同步写入后能查到距离
- [ ] 旧结构数据库（`activity` 无 `distance_m` 列，含若干运动行和对应原始数据）打开后：列被加上，已有行的 `distance_m` 被补成原始数据里的值，其他列不变、行数不变
- [ ] 同一运动有两份原始数据（不同 fetched_at，距离不同）时，迁移结果取后抓取的值
- [ ] 原始数据里没有对应条目的运动行，迁移后 `distance_m` 为 None
- [ ] 多账号：迁移只用本账号的原始数据补本账号的行（两个账号有相同 activity id 时不串号）
- [ ] 迁移幂等：再次打开同一数据库不报错、数据不变
- [ ] 迁移不改动 food_log、manual_weigh_in 等非 Garmin 表，也不改动其他 Garmin 表
- [ ] 重复同步同一时间段不产生重复行，`distance_m` 为最新值
- [ ] `rebuild` 后 `distance_m` 与在线同步结果一致

### 接口与页面
- [ ] `/api/activities` 的每条 item 含 `distance_m`，值与表一致（含 null）
- [ ] `/api/activities/{id}` 返回表中的 `distance_m`，null 时仍返回 null
- [ ] 接口只返回当前登录账号的运动（沿用现有测试，不得退化）
- [ ] 运动页：`distance_m` 为 null 或 0 时详情显示"—"、列表不显示距离；为 10000 时详情显示"10.00 km"，列表显示"10.00 km"

## 涉及文件
- src/garmin_recovery/ingest/parse.py
- src/garmin_recovery/storage/db.py
- src/garmin_recovery/web/app.py
- src/garmin_recovery/web/static/pages/sport.js
- tests/test_parse.py、tests/test_storage.py、tests/test_web_api.py（或新建 tests/test_activity_distance.py）
- tests/fixtures/：已有 `activities.json`（含 `distance: 10000.0`）和 `structure/activities.json`（含 `distance: 0`），够用；如需负数/缺失样例，在测试里内联构造

## 开放问题
1. **距离为 0 怎么存**：本规格写的是"存 0、显示为—"（来源忠实，前端处理）。另一种是解析时就把 0 存成 None。建议按本规格。
2. **迁移方式**：本规格写的是"打开数据库时自动只补距离"，部署后无需人手动操作。另一种是只加列、再让用户在 NAS 上执行一次 rebuild（目前没有 rebuild 的 CLI 命令，还得另加）。建议按本规格。
