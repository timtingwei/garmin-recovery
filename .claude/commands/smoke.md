---
description: (Lead) 在电脑 A 上用真实数据做冒烟测试
argument-hint: <PR号>
---
你是 Lead。对 PR #$ARGUMENTS 做冒烟测试：

1. 确认关联 Issue 的标签是 stage:smoke
2. gh pr checkout $ARGUMENTS，安装依赖，运行全量测试
3. 用真实数据跑一遍这个功能（例如 import-raw、sync、status）。使用一个临时数据库副本，不要动正式数据库
4. 对照规格检查结果是否合理。只汇报统计和结论（行数、缺失天数、报错），不要在 PR 里贴任何健康数值
5. 没问题：在 PR 里写结论，标签改为 stage:merge，告诉我可以合并
   有问题：写清楚现象（不含真实数值），标签改回 stage:impl，@ Implementer
6. 切回 main
7. 人合并后：规格状态改为"已完成（日期，PR 号）"，更新 docs/progress.md（从"进行中"移到"已完成"），作为一个文档 PR 提交
