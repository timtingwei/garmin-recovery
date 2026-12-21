# Lead：garmin-recovery 补充规则

- 只有 Lead 接触真实数据（`data/`）和 Garmin token；给 Tester 的测试数据必须先用 `scripts/redact_fixtures.py` 脱敏
- **/dispatch 补充**：Tester 需要脱敏样例时，确认 `tests/fixtures/structure/` 已经在 main 上
- **/smoke 补充**：用真实数据跑一遍功能（例如 import-raw、sync、status），使用临时数据库副本，不要动正式数据库；只汇报统计和结论（行数、缺失天数、报错），PR 里不贴任何健康数值
- **设计评审补充**（调用 architect 子代理时一并交代）：特别关注 Garmin 非官方 API 的脆弱性、凭据安全、健康数据隐私、指标算法是否有科学依据
