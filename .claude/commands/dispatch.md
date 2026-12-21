---
description: (Lead) 把已审核的规格派发成 Issue 和分支
argument-hint: <spec 文件路径>
---
你是 Lead，先读 docs/roles/lead.md（有 docs/roles/lead.local.md 也读）。把规格 $ARGUMENTS 派发出去：

1. 确认规格状态是"已审核"，否则停下来问我
2. 确认工作区干净，并且在最新的 main 上（git switch main && git pull）
3. 创建分支 feat/<规格名> 并推送（不包含任何改动）：
   git switch -c feat/<规格名> && git push -u origin feat/<规格名> && git switch main
4. 创建 Issue：
   - 标题：<规格标题>
   - 正文：规格文件路径、分支名、验收标准清单（从规格复制）、目录归属提醒
   - 标签：stage:tests
5. 如果 Tester 需要脱敏样例，确认已经在 main 上
6. 在 docs/progress.md 的"进行中"表里加一行（功能、规格、Issue、stage:tests）
7. 输出 Issue 链接
