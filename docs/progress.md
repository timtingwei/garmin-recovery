# 项目进度（Lead 维护）

- 更新：2026-12-25
- 用途：换机器、换会话、换人时的交接文档。**每台电脑开工前先读这里，再看 `gh issue list`。**
- 分工：Issue 的 `stage:*` 标签记录"现在轮到谁"；本文件记录"全局做到哪、还剩什么"。
- 维护时机：规格派发、PR 合并、新增待办或已知问题时，由 Lead 更新（见 docs/workflow.md）。

## 进行中
| 功能 | 规格 | Issue / PR | 当前阶段 | 负责 |
|---|---|---|---|---|
| 简化消耗与预计达成（后端） | specs/energy-simple.md | #63 | stage:merge（PR #64） | 本机 jamie56 |
| 缺口口径统一 + 简化方案 界面 | specs/deficit-unify.md、specs/energy-simple.md | #60 | stage:merge（PR #65，等 #64 合并后改 base 为 main） | 本机 jamie56 |

## 待办（按优先级）
- [ ] #9 ingest：运动记录补存距离（distance_m）——补 parse、表结构迁移、测试，然后 rebuild；运动列表和详情页会用到
- [ ] #4 保留范围型原始数据的历史版本——优先级低，只在"改日期后又删除"再 rebuild 时出现，属于已接受的已知限制

## 已完成
| 功能 | 规格 | PR | 合并日期 |
|---|---|---|---|
| 数据获取与本地存储 | specs/ingest-garmin.md | #3 | 2026-11-21 |
| 设计与规格（界面样稿、ADR-004） | — | #5 | 2026-11-21 |
| 指标算法：恢复分、负荷、睡眠需求 | specs/metrics.md | #7 | 2026-11-21 |
| 网页、登录与 API | specs/web.md | #10 #12 | 2026-11-21 |
| 饮食记录与减重分析 | specs/nutrition-weight.md | #14 #17 | 2026-11-21 |
| 部署到家庭 NAS（含阿里云镜像 ADR-007/008） | specs/deploy-nas.md | #16 #18 #20 #21 | 2026-11-21 |
| 网页后续第 2 轮（同步状态、网页绑定 Garmin、家庭成员、改密码） | specs/web-followup-2.md | #24 #26 | 2026-11-22 |
| 每日缺口目标、减重进度、健康习惯分 | specs/deficit-health.md | #29 #31 | 2026-11-22 |
| 饮食页改版、常用组合、拍照识别（ADR-009） | specs/food-photo.md | #34 #36 | 2026-11-23 |
| 修复：网页文件不长期缓存 | — | #37 | 2026-11-23 |
| 同步时重拉不完整的日子 | specs/ingest-refetch.md | #44 | 2026-12-20 |
| 消耗口径修正、缺口统一、连续达成、月历、HRV 进度（PR A 后端） | specs/deficit-streak.md | #45 | 2026-12-20 |
| 同上（PR B 界面与算法说明） | specs/deficit-streak.md | #47 | 2026-12-21 |
| 体重趋势、每周速度、预计达成修正与手动体重管理（含诊断脚本 #53） | specs/weight-fix.md | #56 | 2026-12-21 |
| 缺口口径统一、达成锁定、待确认、预计达成 explain（PR A 后端） | specs/deficit-unify.md | #61 | 2026-12-25 |

## 已知问题 / 运维提醒
- #61、#64、#65 一起部署（2026-12-26 统一冒烟已通过）。部署后在她的手机上确认：一次性「算法已更新」提示、各处 ⓘ 算式能手算对上、点「今天吃完了」后第二天早上徽章还在、昨天未同步时显示「待确认」
- 回退：应用配置里把 `:latest` 改成 `sha-0788229`（#61 合并前的 main）重建即可。新增的 day_finish 表旧版本不读，不用删；回退期间点过的「吃完了」重新升级后仍然有效
- 2026-12-25 起开发机换成 jamie56（~/garmin-recovery），已配好，本机没有真实数据，冒烟照旧在 NAS
- 已部署到 NAS：#44 #45 #47（2026-12-21）
- 仓库已改为公开（2026-12-20），GitHub Actions 免费运行，不再受账单影响
- 冒烟方式：分支 `src` + `smoke_check.py` 打包，用户手动传到 NAS 的 `/share/Container/garmin-recovery/smoke*/`，在容器终端里用 PYTHONPATH 加载分支代码、GARMIN_DB_PATH 指向正式库的 sqlite 副本运行（开发机连不到 NAS 的 TCP 端口）
- Garmin 每分钟心率只保留约 4–5 个月，同步不能中断这么久，否则历史数据无法补回
- 家人账号 12-02 的一条 Garmin 体重是误填：在 Garmin Connect 删除后，容器里运行 `garmin-recovery backfill u2 --days 20` 补拉（2026-12-19）
- 手动体重的修改/删除：2026-12-21 已做（#56），网页上只能改删手动记录；Garmin 来源的在 Garmin Connect 删除，超过 14 天的还需补拉一次
- #56 待部署到 NAS；部署后人在手机上确认：最近称重列表与改删、改删后今日页/趋势页刷新、今日每日反馈、减重进度的称重速度参照和基础代谢提示
- 体重诊断：`scripts/weight_check.py <账号名>`（容器里运行，自动复制正式库，只读）
- 复查项：家人账号手表校正启用后（预计 2027-01 上中旬），用 `scripts/weight_check.py` 看每周校正系数是否稳定、是否顶到 ±30% 上限（energy-simple；旧的 weight-fix 校准与基础代谢口径问题已被它取代）
- 可疑称重口径的已知问题见 #66（含首次称重无法判断的补充），需先写规格
- 家人账号 12-09 的手动体重经确认是真实读数（次日水分回落），不要删
- NAS 更新方式：拉镜像 → 删除 Docker 容器 → 用同一份 YAML 重建应用（Container Station 2.x，见 docs/deploy.md）

## 纠正记录
- 2026-12-25：Codex（PR 61）要求把 tests/unifyworld.py 挪进 fixtures；项目惯例是 *world.py 辅助模块放测试根目录（已有 6 个），判断为规则歧义而非错误 → 落到规则：AGENTS.md 编码约定写明静态数据放 fixtures、构造数据的 *world.py 放测试根目录
- 2026-12-21：Codex（PR 56）指出同步/补拉后新增的前端缓存（最近称重）没失效，与 PR 26、PR 47 同类（第 2 次以上）→ 升级为检查：app.js 统一用 `clearFoodCaches()`，并加静态回归测试 `test_recent_weights_cache_cleared_with_food_cache`。以后新增前端缓存时要并入统一失效函数

## 下一步要决定的事
- （无）。2026-11-24 已决定：按项目分配机器，Codex 统一审查，不做多机接力
