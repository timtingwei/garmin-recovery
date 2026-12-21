---
description: (Lead) 把本项目里验证过的通用改进回写到 project-template，开模板 PR
argument-hint: [要回写的内容，可选；不写就自己找候选]
---
你是 Lead，先读 docs/roles/lead.md。把本项目的通用改进回写模板。补充说明：$ARGUMENTS

1. 找候选（$ARGUMENTS 指定了就只看指定的）：
   - `*.local.md` 里的规则
   - progress.md"纠正记录"里落到规则或检查（钩子、脚本、审查准则）的条目
   - 本项目新增的、和具体业务无关的钩子、脚本、命令
   - AGENTS.md 标记段落外、其实是通用的条目
2. 逐条判断能不能通用：去掉项目名、表名、规格号等具体内容后还成立，并且在本项目至少用过一次、有效果。列成表给我看（候选、改写成通用的写法、放到模板哪个文件、依据），等我选
3. 把模板仓库 clone 到临时目录（scratchpad），创建分支 `feat/<简短英文名>`。按我选的改：
   - 只改 manifest 里的 owned / blocks / union 文件和 manifest 本身；改 blocks 文件时只改标记里面
   - 新增文件时，在 `.template/manifest` 里加上分类
   - CHANGELOG.md 按开头的规则定下一个版本号，加一节"vX.Y.Z（日期）"，写明改了什么、来自哪个项目
4. 开模板 PR：正文写来源（项目、PR 号、纠正记录条目）、改了什么、没回写什么及原因；告诉我 PR 链接
5. 我合并后：在模板的合并提交上打这个版本标签并推送（`git tag vX.Y.Z <合并提交> && git push origin vX.Y.Z`），然后在本项目运行 /sync-template（同步时会删掉 .local.md 里已经进了模板的重复规则）
