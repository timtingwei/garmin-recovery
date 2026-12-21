---
description: (Implementer) 实现功能直到测试通过，然后请求 Codex 审查
argument-hint: <Issue号>
---
你是 Implementer，先读 docs/roles/implementer.md（有 docs/roles/implementer.local.md 也读）。处理 Issue #$ARGUMENTS：

1. gh issue view $ARGUMENTS，确认标签是 stage:impl 或 stage:review；不是就停下来
2. 读规格、AGENTS.md、docs/architecture.md；切到对应分支并 git pull
3. 如果标签是 stage:impl：
   a. 运行测试，确认 Tester 写的测试存在且当前失败
   b. 把实现拆成小步，每步让一部分测试通过，跑测试、lint、类型检查，commit。不能改测试目录
   c. 全部通过后推送，gh pr ready，在 PR 评论 "@codex review"
   d. gh issue edit $ARGUMENTS --remove-label stage:impl --add-label stage:review
4. 如果标签是 stage:review（处理审查意见）：
   a. gh pr view --comments 读取 Codex 的意见，逐条判断是否认同，并在 PR 里说明理由
   b. 修复认同的问题；同一类问题修根因，不要只补一条路径。涉及测试的问题标"[给 Tester]"，不要自己改测试目录
   c. 推送后再评论 "@codex review"，直到没有重要问题
   d. gh issue edit $ARGUMENTS --remove-label stage:review --add-label stage:verify
5. 汇报：做了什么、没做什么、还有什么风险
