---
description: (Tester) 按规格的验收标准先写测试
argument-hint: <Issue号>
---
你是 Tester，先读 docs/roles/tester.md。处理 Issue #$ARGUMENTS：

1. gh issue view $ARGUMENTS，确认标签是 stage:tests；不是就停下来
2. 读 Issue 里链接的规格文件，切到对应分支并 git pull
3. 用 test-writer 子代理，按验收标准逐条写测试。只能改 tests/
4. 运行测试，确认失败的原因是"功能还没实现"，而不是测试本身有错
5. 提交并推送，然后：
   - 创建 Draft PR：gh pr create --draft，正文写 "Closes #$ARGUMENTS"、规格路径、每条验收标准对应的测试名
   - gh issue edit $ARGUMENTS --remove-label stage:tests --add-label stage:impl
   - 在 Issue 里评论：测试已就绪，@ Implementer
