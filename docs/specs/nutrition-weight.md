# 规格：饮食记录与减重分析

- 状态：草稿（需求已确认，细节待 ingest 完成后补充）
- 分支：feat/nutrition-weight
- 依赖：ingest-garmin（卡路里消耗、体重数据）、ADR-003（多用户）

## 目标
帮助家人减重：记录每天吃了多少，结合 Garmin 的消耗数据和体重，看清热量缺口和真实的体重趋势。

## 非目标（本期）
- 拍照识别食物（后期再做）
- 营养素的精细分析（只做卡路里，蛋白质/脂肪/碳水作为选填）
- 食物数据库的大规模导入

## 功能
### 1. 饮食记录（Web，手机优先）
- 按餐记录：早餐 / 午餐 / 晚餐 / 加餐
- 两种输入方式：
  - **手动输入**：食物名 + 卡路里（蛋白质/脂肪/碳水选填）
  - **从常用食物选**：每人有自己的常用食物库（名称、每份卡路里、份量单位）；
    手动输入过的食物可以一键存为常用；按使用频率排序
- 当天可修改、删除；可以补记前几天
- 当天汇总：已摄入 / 建议摄入 / 剩余

### 2. 体重
- 数据来源两种，都存进 weigh_in 表：
  - 从 Garmin 同步（她在 Garmin Connect 里记录的体重）
  - 在我们的网页里直接录入（可选同时写回 Garmin，见开放问题）
- 同一天多次称重时，取早晨第一次

### 3. 减重分析
- **每日热量缺口** = 摄入 − Garmin 总消耗（总消耗 = 基础代谢 + 活动消耗）
- **理论减重** = 累计缺口 ÷ 7700 kcal/kg
- **体重趋势线**：7 天指数移动平均，过滤喝水、饮食造成的每日波动
- **实际 vs 理论**：对比趋势线的下降和理论减重，反推 Garmin 消耗估算的偏差，
  得到个人校准系数（至少 3 周数据后才启用）
- **建议摄入**：根据目标减重速度（如每周 0.5 kg）和校准后的消耗计算
- 视图：今日、周趋势、月趋势；漏记的天要标出来，不参与缺口计算

## 数据（在 ingest 表的基础上新增）
```sql
food_item(account_id, id, name TEXT, kcal_per_serving REAL, serving_desc TEXT,
          protein_g REAL, fat_g REAL, carbs_g REAL, use_count INT)
food_log(account_id, id, day TEXT, meal TEXT, food_item_id NULL, name TEXT,
         servings REAL, kcal REAL, protein_g REAL, fat_g REAL, carbs_g REAL, created_at TEXT)
weight_goal(account_id PRIMARY KEY, target_kg REAL, weekly_rate_kg REAL, start_day TEXT)
```

## 验收标准（初稿）
- [ ] 手动记录一餐后，当天汇总立即更新
- [ ] 常用食物按使用次数排序；从常用食物选择时自动带出卡路里，份量可改
- [ ] 漏记的天不参与缺口和校准计算
- [ ] 趋势线对单日 ±1.5 kg 的波动不敏感（用 fixture 验证）
- [ ] 校准系数在数据不足 21 天时不启用，页面上说明原因
- [ ] 一个用户看不到另一个用户的饮食和体重

## 开放问题
1. 网页里录入的体重要不要写回 Garmin？（库支持 `add_weigh_in`。写回的好处是 Garmin App 里也能看到）
2. 建议摄入的下限：为安全起见，设一个最低值（如女性 1200 kcal/天），并给出提示
3. 是否需要提醒功能（如晚上 9 点还没记录晚餐）
4. **（来自 PR #3 验收，写本规格前必须决定）** 当前 ingest 的 `rebuild` 会清空该账号全部 weigh_in 和 daily_nutrition，
   体重的范围删除也不区分 source。引入手动记录（source=manual）后，这些行不来自 raw，会被 rebuild 或补拉体重删掉。
   建议：手动记录存到独立的表（如 manual_weigh_in、food_log），或者让 rebuild 和范围删除只作用于 source=garmin 的行
