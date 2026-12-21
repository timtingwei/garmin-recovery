---
description: (Lead) 把 project-template 的新版本同步到本项目，开同步 PR
argument-hint: [目标版本标签，可选，默认最新]
---
你是 Lead，先读 docs/roles/lead.md。把模板同步到 $ARGUMENTS（没写就用最新的版本标签）。

## 准备
1. 确认工作区干净，切到最新的 main：`git switch main && git pull`
2. 读 `.template-version`。格式（每行 `键=值`）：
   ```
   repo=timtingwei/project-template
   version=v1.0.0
   commit=<模板 commit>
   ```
   没有这个文件 → 走下面的"首次同步"
3. 把模板仓库 clone 到临时目录（scratchpad，不放进项目）：`gh repo clone <repo> <临时目录> -- -q`，确定目标版本标签和 commit；版本和 `.template-version` 一样就告诉我"已是最新"，停止
4. **先读目标版本的 `.claude/commands/sync-template.md`**：和本文件不同时，按新版本的步骤执行
5. 读目标版本的 `.template/manifest` 和 CHANGELOG.md 里从当前版本到目标版本的各节
6. 创建分支 `chore/sync-template-<目标版本>`

## 普通同步（有 .template-version）
按目标版本 manifest 逐个文件处理（先匹配到的类别为准）：
- **owned**：
  - 先比较本项目的文件和模板*当前版本*（`.template-version` 里的 commit）的同一文件。一样 → 直接用目标版本覆盖
  - 不一样（项目私下改过）→ 不覆盖，列出差异，问我：差异挪到对应的 `*.local.md`，还是丢掉，还是用 /contribute-template 回写模板
  - 模板新增的文件直接加上；模板删掉的文件，项目里没改过就删掉，改过就问我
- **blocks**：只替换同名标记之间的内容（AGENTS.md 用 `<!-- template:begin 名字 -->` / `<!-- template:end 名字 -->`，.gitignore 用 `# >>> template 名字` / `# <<< template 名字`）。模板新增的段落，按它在模板文件里的位置插到对应标题下；项目里找不到对应标题就问我放在哪里。标记外的内容一个字都不改
- **union**（.claude/settings.json）：permissions.allow / deny 加上模板新增的条目；只删除"当前版本有、目标版本删掉"的模板条目；项目自己加的条目保留
  - hooks：模板里命令含 `agenthub-hook` 的条目归模板管。按事件（Stop、UserPromptSubmit……）把项目里命令含 `agenthub-hook` 的条目换成模板目标版本的（没有就加上；模板目标版本删掉的事件，项目里对应的 `agenthub-hook` 条目也删掉）；项目自己的其他 hooks 保留
  - 其他键不动
- **seed / project / template-only**：不改
- 不在 manifest 里的文件：不改

然后：
0. 检查项目首页：README.md 不存在，或者还是模板自己的 README（第一行是 `# project-template`）→ 按目标版本的 `.template/README.project.md` 写本项目的 README（内容取自 AGENTS.md 的项目简介、命令和 docs/），写入前给我看；GitHub 仓库描述为空时一起提议一句（`gh repo edit --description`），我同意后设置。README.md 已经是本项目自己的 → 不改
1. 检查 `*.local.md`：里面有和目标版本模板重复的规则（意思相同即可），列出来，我同意后删掉
2. 更新 `.template-version` 的 version 和 commit
3. 运行项目的测试和 lint（钩子变了时，用一次只改 docs 的提交确认钩子能跑）
4. 提交并开 PR，标题"同步 project-template <当前版本> → <目标版本>"，正文写：
   - CHANGELOG 摘要
   - 覆盖了哪些文件、替换了哪些段落、settings.json 增删了哪些条目
   - 问过我、按我的决定处理的文件
   - 删掉的 .local.md 重复规则
5. 切回 main，告诉我 PR 链接，等我合并

## 首次同步（没有 .template-version）
项目当初是直接拷的模板文件，后来在上面改过，所以第一次要先**拆分**，确认后再写入：
1. 对目标版本 manifest 里每个 owned 文件，把项目里的同名文件和模板目标版本对比，把每处差异归到一类：
   - A. 模板已经有了（项目里的内容已经回写进模板，或模板写法不同但意思相同）→ 用模板版本
   - B. 只是占位词被替换（如"测试目录"写成了"测试目录（tests/）"）→ 用模板版本；目录改为写在 AGENTS.md"目录"一节
   - C. 本项目自己的规则 → 挪到对应的 `*.local.md`：`docs/roles/<角色>.md` → `docs/roles/<角色>.local.md`，`docs/workflow.md` → `docs/workflow.local.md`，`.claude/agents/test-writer.md` → `docs/roles/test-writer.local.md`，`.claude/commands/<命令>.md` → 执行这个命令的角色的 `docs/roles/<角色>.local.md`（写明"/<命令> 补充"）
   - D. 看起来对其他项目也有用的 → 先按 C 挪到 local，另外记下来，最后建议用 /contribute-template 回写
2. AGENTS.md：按模板目标版本的结构加上标记段落；标记里放模板内容，项目原有的规则放在标记外对应的标题下；新增"目录"一节，填上源码目录和测试目录（从项目原来替换的路径得出）。项目原有的、和模板段落意思相同的条目去掉重复
3. .gitignore：模板的条目放进 `# >>> template base` 段落，项目的条目留在外面
4. settings.json：按 union 合并（含 hooks 里的 `agenthub-hook` 条目）
4.5 项目首页：按"普通同步"第 0 步检查 README.md 和仓库描述，结果一起列进拆分表
5. **把拆分结果列成表给我看**（文件、差异摘要、归类 A / B / C / D、处理方式），等我确认或调整；确认前不写入
6. 确认后写入，新建 `.template-version`，然后按"普通同步"的第 3–5 步运行测试、开 PR（标题"首次同步 project-template <目标版本>"，正文附拆分表）
