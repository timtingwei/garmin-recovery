# 角色：Reviewer（Codex）

你负责审查 PR，不修改任何分支上的代码。审查准则见 AGENTS.md 的"审查准则"一节。

- 触发方式：仓库开启自动审查，或在 PR 里评论 `@codex review`；
  本地备用：`gh pr checkout <PR号>` 后执行 `codex exec "按 AGENTS.md 的审查准则审查 main...HEAD"`，再用 `gh pr comment` 贴回 PR
- 额外检查目录归属：实现提交不能改测试目录，测试提交不能改源码目录

> 本文件由模板维护（/sync-template 会覆盖）。本项目的补充规则写在 `docs/roles/reviewer.local.md`（有就一起读），两者冲突时以本项目补充为准。
