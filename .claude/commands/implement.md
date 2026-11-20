---
description: 按已审核的规格实现功能（测试先行）
argument-hint: <spec 文件路径>
---
按规格 $ARGUMENTS 实现功能。

步骤：
1. 读规格、AGENTS.md、docs/architecture.md。如果规格状态不是"已审核"，先停下来问我
2. 如果当前在 main 分支，先切出 feat/<name> 分支
3. 把规格拆成小任务，每个任务：
   a. 用 test-writer 子代理按验收标准写测试，运行确认失败
   b. 写实现，直到测试通过
   c. 运行 AGENTS.md 里的测试、lint、类型检查命令，全部通过
   d. commit（一个任务一个 commit，信息写清楚）
4. 全部完成后，在规格里勾选验收标准，并汇报：完成了什么、跳过了什么、还有什么风险
