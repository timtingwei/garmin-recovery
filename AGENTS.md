# 项目规则（Claude Code 与 Codex 共用；CLAUDE.md 是本文件的软链接）

> 由 project-template 生成。标 `<TODO>` 的地方在 /bootstrap 时填写，填完删掉标记。
> `<!-- template:begin/end -->` 之间的内容由模板维护，`/sync-template` 会整段替换，不要在里面改；本项目的规则写在标记外面。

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

## 目录
<!-- 下面两行的格式不要改：.githooks/pre-commit 从这里读取（反引号里写一个目录，以 / 结尾） -->
- 源码目录：`src/`
- 测试目录：`tests/`

<!-- template:begin workflow -->
## 工作流程（按项目分配，见 docs/workflow.md）
本项目由一台开发机上的 Claude Code 负责，按阶段依次扮演 Lead → Tester → Implementer；Codex 统一审查。
**开始工作前先读 docs/progress.md（全局进度）、docs/workflow.md 和当前阶段的 docs/roles/<角色>.md（有对应的 .local.md 也要读）。**
1. 新功能先在 docs/specs/ 写规格（模板 docs/specs/_template.md），人审核后再开发
2. Tester（test-writer 子代理）先写测试并确认失败 → Implementer 写实现直到通过 → Codex 审查 → Tester 验收 → Lead 冒烟测试 → 人合并
3. 每个功能一个分支 feat/<name>，通过 PR 合并到 main，不直接推 main
4. 目录归属：Implementer 不改测试目录，Tester 不改源码目录（目录见上面"目录"一节）
5. 进度用 GitHub Issue 的 stage:* 标签表示；全局进度写在 docs/progress.md
<!-- template:end workflow -->

<!-- template:begin needs -->
## 待你处理的标记（agent-hub 会据此建 Issue 并提醒）
- 需要人决定的事：单独写一行 `【待你决定】<一句话：要决定什么>`
- 需要人动手的事（合并 PR、补数据、在某台机器上执行命令等）：单独写一行 `【待你操作】<一句话：要做什么>`
- 纯汇报、已经做完的事不加标记；同一件事不要在后续回复里重复标记
- 标记行只写功能、要决定什么和链接（PR / Issue），不写业务数据、真实数值、路径、账号或令牌
- 要人合并 PR 时写出 PR 的完整链接（agent-hub 看板据此在 PR 合并后把这条归到"可关闭"）
- 人在会话里说某件【待你操作】已经做完：用 `gh issue list -R timtingwei/agent-hub --state open --label project:<本仓库名> --json number,title` 找到对应的 Issue，确认是同一件事后用 `gh issue close <号> -R timtingwei/agent-hub -c "已在会话中确认完成"` 关掉；对不上或拿不准是哪一条时先问人，不要猜
- 标记行写在行首，不要放进代码块
<!-- template:end needs -->

## 审查准则（Codex 审查 PR 时遵循）
<!-- template:begin review -->
- 对照 PR 描述里链接的规格文件，逐条检查验收标准是否真的被实现和测试覆盖
- 优先级：正确性 bug > 敏感数据或凭据泄露 > 违反架构约束 > 其他
- 检查目录归属：实现提交不能改测试目录，测试提交不能改源码目录
- 只报告确定的问题，说明触发条件和后果；风格类意见最多 3 条
- 同一类问题已经在本 PR 或之前的 PR 里指出过一次，这次又出现时，在评论里建议把它变成自动检查（测试、lint 规则或钩子），写明要检查什么
- 不要直接修改功能分支，意见写在 PR 评论里
<!-- template:end review -->
- 本项目的优先级（细化上面一条）：正确性 bug > 健康数据或凭据泄露 > 多账号数据串号（查询缺少 account_id）> 违反架构约束 > 其他
- 特别检查：时区（只能用 *GMT 字段）、缺失数据被当成 0、重复同步产生重复行、限流和重试逻辑

## 架构约束
<!-- template:begin architecture -->
- 新增第三方依赖必须先在 docs/decisions/ 写 ADR
<!-- template:end architecture -->
- 分层：ingest（数据获取）→ storage（持久化）→ metrics（指标计算）→ report（展示）
- metrics 层必须是纯函数，不访问网络和数据库，便于测试

## 编码约定
<!-- template:begin coding -->
- 测试数据只用虚构或脱敏的数据，放在测试目录的 fixtures 下
<!-- template:end coding -->
- 本项目对上一条的细化：静态数据文件（JSON 等）放 `tests/fixtures/`；用代码构造虚构数据集的辅助模块（`tests/*world.py`，如 streakworld.py、unifyworld.py）放测试目录根部，与 conftest.py 同级。两者都只能含虚构或脱敏数据
- 所有公开函数加类型注解
- 指标算法必须在 docstring 里写明公式和参考来源

## 禁止
<!-- template:begin forbidden -->
- 不要提交任何账号、密码、token、cookie、.env 文件或真实 / 敏感数据
- 不要为了让测试通过而修改测试断言；如果断言本身有误，先说明理由
- 不要擅自修改已合并的 ADR，要改就新写一份 ADR 取代它
- 不要修改模板自有的文件（见 .template/manifest）；本项目的补充写进对应的 *.local.md
<!-- template:end forbidden -->

