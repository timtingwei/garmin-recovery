# 开发机迁移（换一台机器继续开发）

通用清单。每个项目在自己的 `docs/deploy/` 下补一份具体清单（哪些目录不在 Git 里、凭据放在哪、验证命令）。

## 一、原则
- **代码、规格、进度都在 Git 里**：`git clone` 就能继续；「现在轮到谁」看 Issue 的 `stage:*` 标签，「全局做到哪」看 `docs/progress.md`
- **真实数据和凭据不进 Git**，也不走网盘、聊天工具、邮件；只用公司认可的内网或加密方式拷贝
- 换机器前先把进度写进 `docs/progress.md` 并合并，新机器上的会话只靠仓库就能接上

## 二、通常不在 Git 里、要单独处理的

| 东西 | 常见位置 | 处理 |
|---|---|---|
| 业务原始文件、真实数据 | `data/`、`inbox/`、`exports/`（见 `.gitignore`） | 按项目规定的安全方式拷；用不到的不拷 |
| 凭据 | `.env`、`*.key`、`credentials*.json`，或只在服务器上 | 能不放开发机就不放；需要时在新机器上重新申请 / 填写，不从旧机器拷 |
| Claude 的记忆 | `~/.claude/projects/<项目路径换成 - 的目录名>/memory/` | 整个目录拷过去；新机器项目路径不同时，目录名跟着改（`/home/alice/proj` → `-home-alice-proj`） |
| Claude 本机设置 | `.claude/settings.local.json` | 可选 |
| Git 钩子路径 | `.githooks/` 在 Git 里，`core.hooksPath` 是本机设置 | 每台机器 `git config core.hooksPath .githooks` |
| 虚拟环境、缓存 | `.venv/`、`node_modules/`、各种 cache | 不拷，重新安装 |

## 三、旧机器上（离开前）
1. 每个工作树确认没有未提交、未推送的改动：
   ```
   git worktree list
   git status --short      # 每个工作树里
   git log @{u}..          # 有输出 = 有没推送的提交
   ```
2. Lead 更新 `docs/progress.md`，合并到 main
3. 打包不在 Git 里的东西（目录按项目改），传完删掉包：
   ```
   tar czf ~/<项目>-local.tgz data inbox exports
   tar czf ~/<项目>-memory.tgz -C ~/.claude/projects/<旧目录名> memory
   ```

## 四、新机器上
1. 装工具：git、GitHub CLI（`gh auth login`）、项目的语言工具链、Claude Code
2. 克隆、安装、设钩子：
   ```
   git clone <仓库地址> && cd <项目>
   <安装依赖，如 uv sync>
   git config core.hooksPath .githooks
   ```
3. 放回本地文件和 Claude 记忆（`mkdir -p ~/.claude/projects/<新目录名>` 后解包）
4. 验证：测试、lint、类型检查、命令行 `--help`、`gh issue list`
5. 打开 Claude Code，先读 `docs/progress.md`、`docs/workflow.md`，再看 Issue 接着做

## 五、不受影响的
- GitHub 上的 Issue、PR、Actions 工作流、Codex 审查集成
- 自托管 runner、测试服务器（它们不连开发机）；只有「往开发机传文件」的地址要换
