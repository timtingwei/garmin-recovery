# 开发工作流（按项目分配，Codex 统一审查）

> **协作模式：按项目分配（2026-11-24 起，正式模式）**
> 一个项目一台开发机。本项目由一台机器上的 Claude Code 按阶段依次扮演 Lead → Tester → Implementer，Codex 统一审查。
> - **Tester 阶段交给全新上下文的子代理**（test-writer），只给它规格和脱敏样例，
>   不给实现思路，保持测试的独立性
> - Implementer 阶段在 Claude 主会话里进行，仍然不能改 tests/；认为测试有误时在 PR 里写明理由，
>   再切回 Tester 角色（子代理）处理
> - 所有机器用同一个 GitHub 账号；"@ 某角色"改成在 PR/Issue 评论里写明"[给 Tester]"等
> - 同一项目内需要并行时，在同一台机器上用 git worktree 开多个会话，不跨机器交接
> - 下文的"电脑 A/B/C"统一指本项目开发机；多机接力（按阶段分机）不再使用，角色划分、标签和目录归属规则照旧
> - 通用结构的模板仓库：timtingwei/project-template（新项目从它生成）

## 角色
| 角色 | 机器 | 负责 | 可以改的目录 |
|---|---|---|---|
| **Lead（总控）** | 电脑 A（本服务器） | 架构、ADR、规格、拆任务、真实数据冒烟测试、最终合并 | `docs/`、`AGENTS.md`、`.claude/`、`scripts/` |
| **Implementer（实现）** | 电脑 B（同事的 Claude Code） | 按规格和测试写实现代码 | `src/`、`pyproject.toml` |
| **Tester（测试）** | 电脑 C（Claude Code） | 测试先行：按验收标准写测试；实现完成后做验收 | `tests/` |
| **Reviewer（审查）** | Codex（云端或任意电脑） | 审查 PR，意见写在 PR 评论里 | 不改代码 |
| **人** | — | 审规格、处理争议、点合并按钮 | — |

**目录归属是硬规则**：Implementer 不改 `tests/`，Tester 不改 `src/`。
实现方不能改测试，就不能靠改断言让测试通过；认为测试写错了，就在 PR 里提出，由 Tester 改。

## 数据隐私（必须遵守）
- 真实健康数据（`data/`）和 Garmin token **只存在电脑 A**，不进 Git，不拷贝到其他机器
- 电脑 B、C 只用 `tests/fixtures/` 里的虚构数据或脱敏数据（由 Lead 用 `scripts/redact_fixtures.py` 生成）
- 用真实数据跑的验证只在电脑 A 做（见流程第 8 步）

## 任务看板：GitHub Issue + 标签
每个功能对应一个 Issue，用标签表示当前轮到谁：

| 标签 | 轮到 | 做完后改成 |
|---|---|---|
| `stage:tests` | Tester 写测试 | `stage:impl` |
| `stage:impl` | Implementer 写实现 | `stage:review` |
| `stage:review` | Codex 审查 → Implementer 修复 | `stage:verify` |
| `stage:verify` | Tester 验收 | `stage:smoke` |
| `stage:smoke` | Lead 真实数据冒烟测试 | `stage:merge` |
| `stage:merge` | 人合并 | 关闭 Issue |
| `blocked` | 有争议，等人决定 | — |

每台电脑开工时先看有没有轮到自己的 Issue：`gh issue list --label stage:<自己的阶段>`

## 每个功能的流程
```
1. [Lead]        /spec <需求>   → docs/specs/<名字>.md
2. [人]          审核规格，状态改为"已审核"
3. [Lead]        /dispatch docs/specs/<名字>.md
                 → 创建 Issue（链接规格）、建分支 feat/<名字>、标签 stage:tests
4. [Tester]      /write-tests <Issue号>
                 → 按验收标准写测试（此时应全部失败），推送，开 Draft PR，标签 → stage:impl
5. [Implementer] /implement <Issue号>
                 → 写实现直到测试全部通过，推送，PR 转为 Ready，评论 @codex review，标签 → stage:review
6. [Codex]       审查，意见写在 PR 评论里
7. [Implementer] 处理审查意见（测试相关的意见 @ Tester 处理），审查通过后标签 → stage:verify
8. [Tester]      /verify <PR号>
                 → 全量测试、lint、类型检查、逐条核对验收标准是否被测试覆盖，结论写进 PR，标签 → stage:smoke
9. [Lead]        /smoke <PR号>  → 在电脑 A 用真实数据跑一遍，对照规格检查，标签 → stage:merge
10. [人]         在 GitHub 上 Squash and merge
11. [Lead]        合并后把规格状态改为"已完成"（注明 PR 号），并更新 docs/progress.md
```

**同一时刻一个分支只有一个角色在提交**，标签就是"接力棒"，不是自己的阶段就不要往这个分支推送。
不同功能的分支可以并行，比如 B 在实现功能 1 时，C 可以给功能 2 写测试。

## 一次性设置
### 所有电脑
```bash
gh auth login
gh repo clone <仓库所有者>/garmin-recovery && cd garmin-recovery
git config core.hooksPath .githooks          # 启用"禁止直推 main"的本地钩子
git config user.name "<自己的名字>"
git config user.email "<自己的邮箱>"
```
每次在新机器上启动 Claude Code 时，先告诉它自己的角色：
"你是 Implementer，先读 docs/workflow.md 和 docs/roles/implementer.md"。

### Codex 云端审查
1. 打开 Codex 网页版（chatgpt.com/codex）的设置，连接 GitHub，授权 `garmin-recovery` 仓库
2. 在代码审查设置里为该仓库开启 Code review
3. 在 PR 里评论 `@codex review` 即可触发。Codex 会读取 AGENTS.md 里的"审查准则"

### 仓库所有者（电脑 A）
- 在 GitHub 上把同事和电脑 C 使用的 GitHub 账号加为仓库协作者
- 创建上面那些标签（`gh label create`）

## 规则
- main 只通过 PR 更新。本地钩子会拦截直推；私有仓库在 GitHub 免费版上无法开启服务端分支保护，所以每台电脑都要启用钩子
- 每次开工前先读 `docs/progress.md`，再看 `gh issue list`；进度以这两处为准，不依赖某台电脑上 Claude 的记忆
- 每次开工前先 `git pull`，切到对应分支后再 `git pull`
- 两个角色意见不一致时，加 `blocked` 标签并 @ 仓库所有者，由人来决定
