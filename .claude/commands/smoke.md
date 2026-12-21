---
description: (Lead) 用真实数据做冒烟测试，合并后收尾
argument-hint: <PR号>
---
你是 Lead，先读 docs/roles/lead.md（有 docs/roles/lead.local.md 也读）。对 PR #$ARGUMENTS 做冒烟测试：

1. 确认关联 Issue 的标签是 stage:smoke，并且 Codex 最近一次审查已经完成、没有未处理的重要问题
2. gh pr checkout $ARGUMENTS，安装依赖，运行全量测试
3. 用真实数据跑一遍这个功能。使用临时副本，不要动正式数据
4. 对照规格检查结果是否合理，逐条核对规格的"怎么证明做对了"（含耗时、费用上限；超出算不通过，写明超出多少，由人决定）。PR 里只写统计和结论（数量、错误、耗时），不贴任何真实数值
   有给人看的产物（HTML 等）时，用 `scripts/preview.sh <文件>` 复制到 ~/previews/，把打印的 scp 命令发给人
5. 没问题：在 PR 里写结论，标签改为 stage:merge，告诉我"可以合并"
   有问题：写清楚现象（不含真实数值），标签改回 stage:impl
6. 切回 main
7. 人合并后：规格状态改为"已完成（日期，PR 号）"，更新 docs/progress.md（从"进行中"移到"已完成"；冒烟没覆盖、要人在真实设备上做的写进"待你处理"），作为一个文档 PR 提交
8. 这个功能过程中人或 Codex 纠正过的做法，按 docs/workflow.md"纠正闭环"决定落到哪里，记进 progress.md 的"纠正记录"；检查"维护节奏"是否到了该提议维护规格的时候
