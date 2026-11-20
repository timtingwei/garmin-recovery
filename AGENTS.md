# 项目规则（Claude Code 与 Codex 共用；CLAUDE.md 是本文件的软链接）

## 项目简介
从 Garmin tactix Delta Solar（Fenix 6 平台）提取健康数据，做 WHOOP 风格的
恢复（Recovery）/ 负荷（Strain）/ 睡眠分析。
架构见 docs/architecture.md，决策记录见 docs/decisions/，功能规格见 docs/specs/。

## 技术栈（形态见 ADR-001：自托管 Web + PWA）
- 后端：Python 3.12+，FastAPI，依赖管理 uv
- 前端：手机优先的响应式网页 + PWA（具体框架待定，确定后写 ADR）
- 同步：定时任务每天拉取 Garmin 数据
- 存储：SQLite
- 测试 pytest，Lint/格式化 ruff，类型检查 mypy

## 命令
- 安装: uv sync
- 测试: uv run pytest            # 每次改完必须跑
- Lint: uv run ruff check . && uv run ruff format --check .
- 类型检查: uv run mypy src

## 工作流程
1. 新功能先在 docs/specs/ 写规格（模板 docs/specs/_template.md），人审核后再开发
2. 先写测试（确认失败）→ 再写实现 → 测试通过 → 小步 commit
3. 每个功能一个分支 feat/<name>，通过 PR 合并到 main，不直接推 main
4. PR 由 Codex 交叉审查（评论 `@codex review` 或在另一台机器本地审查）

## 架构约束
- 分层：ingest（数据获取）→ storage（持久化）→ metrics（指标计算）→ report（展示）
- metrics 层必须是纯函数，不访问网络和数据库，便于测试
- 新增第三方依赖必须先在 docs/decisions/ 写 ADR

## 编码约定
- 所有公开函数加类型注解
- 指标算法必须在 docstring 里写明公式和参考来源
- 测试数据用脱敏的 fixture，放 tests/fixtures/

## 禁止
- 不要提交任何账号、密码、token、cookie、.env 文件或真实健康数据
- 不要为了让测试通过而修改测试断言；如果断言本身有误，先说明理由
- 不要擅自修改已合并的 ADR，要改就新写一份 ADR 取代它
