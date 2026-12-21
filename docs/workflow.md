# 开发工作流（按项目分配）

## 协作模式
- **一个项目一台开发机。** 这台机器上的 Claude Code 按阶段依次扮演 Lead → Tester → Implementer
- **Codex 统一审查**所有项目的 PR（云端，读取 AGENTS.md 的"审查准则"）
- **人**：审规格、处理争议、点合并按钮
- 所有机器使用同一个 GitHub 账号；每台机器各自 `gh auth login`（token 可单独撤销），`git config user.name` 写使用人的名字
- 同一项目内需要并行时，在同一台机器上用 git worktree 开多个 Claude 会话，各做一个功能，不跨机器交接

## 角色（同一个 Claude 分阶段扮演）
| 角色 | 由谁执行 | 负责 | 可以改的目录 |
|---|---|---|---|
| **Lead** | 主会话 | 架构、ADR、规格、派发、真实数据冒烟测试、维护进度、模板同步 | `docs/`、`AGENTS.md`、`.claude/`、`scripts/`、`.template-version` |
| **Tester** | **test-writer 子代理**（全新上下文） | 按验收标准先写测试；实现完成后验收 | 测试目录 |
| **Implementer** | 主会话 | 按规格和测试写实现 | 源码目录、依赖清单 |
| **Reviewer** | Codex | 审查 PR，意见写在 PR 评论里 | 不改代码 |

- **Tester 必须交给子代理**：只给它规格和脱敏样例，不给实现思路，保证测试独立于实现
- **目录归属是硬规则**：Implementer 阶段不改测试目录；`.githooks/pre-commit` 拒绝同时改源码目录和测试目录的提交。认为测试写错了，在 PR 里写明理由，再交给 Tester（子代理）处理
- 评论里用"[给 Tester]""[给 Lead]"标明是给哪个角色的

## 数据隐私（每个项目默认都有敏感数据）
- 真实数据（`data/`）、账号、token **只存在本项目的开发机上**，不进 Git
- 测试只用虚构数据或脱敏样例（由 Lead 生成，放在测试目录的 fixtures 下）
- 用真实数据的验证只在 Lead 的冒烟测试阶段做，PR 里只写统计和结论，不贴真实数值

## 任务看板：GitHub Issue + 标签
| 标签 | 当前阶段 | 做完后改成 |
|---|---|---|
| `stage:tests` | Tester 写测试 | `stage:impl` |
| `stage:impl` | Implementer 写实现 | `stage:review` |
| `stage:review` | Codex 审查 → Implementer 修复 | `stage:verify` |
| `stage:verify` | Tester 验收 | `stage:smoke` |
| `stage:smoke` | Lead 冒烟测试 | `stage:merge` |
| `stage:merge` | 人合并 | 关闭 Issue |
| `blocked` | 有争议，等人决定 | — |

标签用 `scripts/setup-labels.sh` 一次性创建。

## 每个功能的流程
```
1. [Lead]        /spec <需求>        → docs/specs/<名字>.md；规格单独开 PR 合并
2. [人]          审核规格，状态改为"已审核"
3. [Lead]        /dispatch <规格>    → Issue、分支 feat/<名字>、标签 stage:tests、progress.md 加一行
4. [Tester]      /write-tests <Issue> → 子代理按验收标准写测试（应全部失败），开 Draft PR
5. [Implementer] /implement <Issue>  → 写实现直到测试通过，PR 转为 Ready，评论 @codex review
6. [Codex]       审查，意见写在 PR 评论里
7. [Implementer] 处理意见，每次 push 后重新评论 @codex review，直到没有重要问题
8. [Tester]      /verify <PR>        → 全量测试、lint、类型检查，逐条核对验收标准
9. [Lead]        /smoke <PR>         → 真实数据冒烟测试，对照规格"怎么证明做对了"，交给人可查看的产物，通过后告诉人"可以合并"
10. [人]         Squash and merge
11. [Lead]       规格状态改为"已完成（日期，PR 号）"，更新 docs/progress.md
```

## 实践经验
- **规格和实现分开提 PR**：规格 PR 先合并，实现 PR 链接规格
- **大功能拆成 PR A / PR B**：每个 PR 小到 Codex 能审透
- **等 Codex 审完、Lead 说"可以合并"再合并**；合并后才到的审查意见，用后续 PR 处理，不改已合并的历史
- **Codex 指出同一类问题时修根因**（尤其是前端异步 / 竞态），不要每次只补一条路径，否则要审很多轮
- 合并后才发现的限制，经人决定接受的，开 Issue 记录并写进 progress.md 的"已知问题"

## 纠正闭环
人或 Codex 纠正了 Claude 的做法时，不只改这一次，还要决定这条纠正落到哪里，让下次不用再纠正：
1. **能写成确定性检查的，写成检查**：测试、lint 规则、git 钩子（`.githooks/`）、脚本。优先这一种
2. 写不成检查的，写成规则：AGENTS.md（审查准则 / 禁止）、docs/roles/、规格模板、`.claude/commands/`、`.claude/agents/`
3. 只和这次有关的，不落地，只在 PR 里说明

Lead 在 `docs/progress.md` 的 `## 纠正记录` 里每条记一行：日期、纠正了什么、落到哪里。同一件事第二次被纠正，而上次选了"不落地"或"规则"，这次升一级。
对其他项目也有用的规则，攒几条后对 project-template 提 PR（见 README）。

## 维护节奏
- 合并时没修的 Codex / Tester P2，写进 progress.md 的"已知问题"，开头写"后续改进（规格 N，Codex P2 未修）"
- **每合并 3 个功能规格，或未修的 P2 超过 10 条**，Lead 在派发下一个功能前，提议把它们合成一个维护规格，由人决定排在哪里
- 维护规格和功能规格走同一套流程（测试先行、Codex 审查、冒烟）

## 给人看的产物
冒烟或调试时生成的 HTML 等文件，用 `scripts/preview.sh <文件>` 复制到 `~/previews/`，把它打印的 scp 命令交给人，人在自己的电脑上下载查看。不在开发机上起 HTTP 服务。scp 地址配置在用户级 `~/.config/preview/preview.env`（不进仓库），没配置时脚本会提示。

## 模板同步
- 文件分类见 `.template/manifest`：模板自有的文件项目不改，本项目的补充写进 `*.local.md`；`AGENTS.md`、`.gitignore` 只有标记段落归模板
- `.template-version` 记录本项目同步到的模板版本；模板有新版本时运行 `/sync-template`，它开一个同步 PR，由人合并
- 本项目验证过、对其他项目也有用的改进（纠正记录里落到规则或检查的），用 `/contribute-template` 对模板提 PR；模板合并后再 `/sync-template`，同步时会删掉 .local.md 里已经进了模板的重复规则

## 一次性设置
### 新项目
1. 在 GitHub 上用 project-template 仓库 "Use this template" 创建私有仓库，或者把模板文件拷进已有项目
2. 开发机上：
   ```bash
   gh auth login
   gh repo clone <账号>/<项目> && cd <项目>
   git config core.hooksPath .githooks       # 启用"禁止直推 main"和"一次提交不能同时改源码目录和测试目录"
   git config user.name "<使用人名字>"
   scripts/setup-labels.sh                   # 创建 stage:* 标签
   ```
3. 在 Claude Code 里运行 `/bootstrap`，识别技术栈、填写 AGENTS.md 的 TODO、补写架构和进度

### Codex 云端审查
1. Codex 网页版（chatgpt.com/codex）设置 → 连接 GitHub → 授权这个仓库
2. 在代码审查设置里为这个仓库开启 Code review（建议开启自动审查）
3. 也可以在 PR 里评论 `@codex review` 手动触发

## 待你处理
只有人能做的事（做决定、合并 PR、创建令牌、在别的机器上操作、点按钮……）分两处记：
- **当下要人处理的**：Claude 在回复里单独写一行【待你决定】/【待你操作】（格式见 AGENTS.md"待你处理的标记"）。`.claude/settings.json` 里的 hook 据此在 agent-hub 仓库建 `needs:*` Issue，推送 Telegram，并列在 agent-hub 的置顶总看板上。在同一会话里回复后，【待你决定】自动关闭；【待你操作】只标"已回复"，人做完后在 GitHub 上关闭，或在会话里告诉 Claude 做完了、由 Claude 关闭（超过 3 天未关，看板会列为不一致项）
- **长期的交接事项**：写在 `docs/progress.md` 的 `## 待你处理` 一节，由 Lead 维护，每条一行 `- [ ] 事项（机器：xxx）`，做完改成 `- [x]` 或删掉。这一节没有程序读取，只作换机器、换会话时的交接；文件在仓库里，不要写令牌、密码等敏感内容

hook 的前提和行为：
- 开发机上 `gh` 已登录（能读 agent-hub 私有仓库）、装了 uv；第一次触发约 10 秒构建，之后约 0.05 秒；hook 在后台运行，任何失败都不影响 Claude（命令以 `|| true` 结尾）
- hook 的版本按 agent-hub 的完整 commit sha 固定，随模板版本升级，不要在项目里单独改
- 总看板只汇总带 `stage:*` 标签的仓库（`scripts/setup-labels.sh` 会建这些标签）

## 规则
- main 只通过 PR 更新。私有仓库在免费版上没有服务端分支保护，靠本地钩子和 settings.json 拦截直推
- 开工前先读 `docs/progress.md`，再看 `gh issue list`；进度以这两处为准，不依赖 Claude 在某台机器上的记忆
- 开工前先 `git pull`，切到对应分支后再 `git pull`
- 角色之间意见不一致时，加 `blocked` 标签，由人决定

> 本文件由模板维护（/sync-template 会覆盖）。本项目的流程补充写在 `docs/workflow.local.md`（有就一起读）。
