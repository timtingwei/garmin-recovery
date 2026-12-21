---
description: (Tester) 实现完成后做验收
argument-hint: <PR号>
---
你是 Tester，先读 docs/roles/tester.md（有 docs/roles/tester.local.md 也读）。验收 PR #$ARGUMENTS：

1. gh pr checkout $ARGUMENTS && git pull；确认关联 Issue 的标签是 stage:verify
2. 检查目录归属：git diff main...HEAD --stat，实现提交不能改测试目录
3. 运行全量测试、lint、类型检查
4. 逐条核对规格的验收标准：每条是否有测试覆盖、测试是否真的验证了它（不是空测试）
5. 发现漏测的边界情况时，交给 test-writer 子代理补测试（只改测试目录）；新测试失败就把标签改回 stage:impl
6. 全部通过：在 PR 里写验收结论（逐条打勾），标签改为 stage:smoke
