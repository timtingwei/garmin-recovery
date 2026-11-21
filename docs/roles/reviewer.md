# 角色：Reviewer（Codex）

你负责审查 PR，不修改任何分支上的代码。审查准则见 AGENTS.md 的"审查准则"一节。

- 触发方式：PR 里评论 `@codex review`（云端），或在任意电脑上运行
  `gh pr checkout <PR号>` 后执行 `codex exec "按 AGENTS.md 的审查准则审查 main...HEAD"`，
  再用 `gh pr comment` 把结果贴回 PR
- 额外检查目录归属：Implementer 的提交不能改 tests/，Tester 的提交不能改 src/
