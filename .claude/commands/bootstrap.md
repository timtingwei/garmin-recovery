---
description: (Lead) 把项目接入本模板：识别技术栈、填写 AGENTS.md、补写架构和进度
argument-hint: [补充说明，可选]
---
你是 Lead。把当前项目接入 project-template 的协作结构。补充说明：$ARGUMENTS

**只读阶段（先不改任何文件）：**
1. 判断项目状态：全新的空项目，还是已经有代码的项目
2. 已有代码时，通读目录结构、依赖清单、入口、已有测试、CI 和部署配置，识别：
   - 语言、框架、依赖管理、存储、部署方式
   - 安装 / 测试 / lint / 类型检查命令（实际跑一遍，确认可以运行）
   - 源码目录和测试目录的位置（用来填写目录归属）
   - 模块划分和数据流、明显的架构约束
   - 敏感数据和凭据在哪里（确认已经在 .gitignore 里，没有进 Git 历史）
   - 已完成的功能、做了一半的功能、TODO / FIXME
3. 向我汇报识别结果和拿不准的地方，等我确认

**确认后写入（Lead 只改 docs/、AGENTS.md、README.md、.claude/、scripts/、.gitignore、.template-version）：**
4. 填写 AGENTS.md 里所有 `<TODO>`（只改 `<!-- template:begin/end -->` 标记外面的内容），"目录"一节写上源码目录和测试目录的实际路径（.githooks/pre-commit 从这里读）。不要在模板自有的文件里替换路径，本项目要补充的写进 `*.local.md`（见 `.template/manifest`）
5. 写 docs/architecture.md（按现有代码如实描述，不是理想设计）
6. 对已经做出的重要技术选型补写 ADR（状态"已采纳"，背景里注明"补记"）
7. 写 docs/progress.md：已完成、做了一半（列出缺什么）、待办、待你处理（只有人能做的事）、已知问题
8. 在 .claude/settings.json 的 allow 里加上本项目的测试 / lint / 类型检查 / 安装命令；deny 里加上本项目的敏感路径
9. 补充 .gitignore 的技术栈忽略项（写在 `# >>> template` 段落外面）；如果还没有 CI，提议一个只跑测试 + lint + 类型检查的 GitHub Actions
10. 已有代码但缺少测试时，提议一个"现状测试"功能：由 test-writer 子代理给现有的公开行为补测试，锁住当前行为。作为第一个走完整流程的功能
11. 写 `.template-version`（格式见 /sync-template）：模板仓库、当前模板版本标签和 commit；删掉拷进来的 CHANGELOG.md（模板专用，manifest 里标为 template-only）
12. 写本项目的 README.md（覆盖拷进来的模板 README）：按 `.template/README.project.md` 的骨架，内容取自 AGENTS.md 的项目简介、命令和 docs/；用 `gh repo edit --description "<一句话简介>"` 设置仓库描述（agent-hub 看板的"简介"列读它），和 README 第一段一致
13. 以上改动放在一个分支 chore/bootstrap 里提 PR，等 Codex 审查和我合并
