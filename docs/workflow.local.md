# 开发工作流：garmin-recovery 补充

## 数据隐私（必须遵守）
- 真实健康数据（`data/`）和 Garmin token 只放在本项目开发机上，不进 Git，不拷贝到其他机器
- 测试只用 `tests/fixtures/` 里的虚构数据或脱敏数据（由 Lead 用 `scripts/redact_fixtures.py` 生成，脱敏结构样例在 `tests/fixtures/structure/`）
- 用真实数据跑的验证只在 Lead 的冒烟阶段做（见 docs/roles/lead.local.md），PR 和 Issue 里不贴任何健康数值
