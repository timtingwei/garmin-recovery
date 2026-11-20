---
description: 推送当前分支、创建 PR 并请求 Codex 审查
---
把当前功能分支交给 Codex 审查：

1. 确认不在 main 分支，工作区干净，测试、lint、类型检查全部通过；任一项不满足就停下来告诉我
2. git push -u origin <当前分支>
3. 如果这个分支还没有 PR，用 gh pr create 创建。PR 描述包括：
   - 对应的规格文件路径
   - 改动摘要
   - 需要审查者重点关注的地方（风险点、不确定的设计）
4. 在 PR 上评论，请求 Codex 审查：
   gh pr comment <PR号> --body "@codex review 请对照 PR 描述里的规格文件和 AGENTS.md 审查：正确性 bug、边界情况、安全问题（尤其是凭据和健康数据泄露）、是否违反架构约束。只报告确定的问题，按严重程度排序。"
5. 输出 PR 链接

之后我说"处理审查意见"时：用 gh pr view <PR号> --comments 读取意见，逐条判断是否认同并说明理由，修复认同的问题，跑测试后 push。
