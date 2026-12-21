# garmin-recovery

Garmin 健康数据的恢复、负荷和营养分析（自托管）。

## 它做什么
- 每天从 Garmin（tactix Delta Solar / Fenix 6 平台）拉取健康数据，存进本地 SQLite
- 计算 WHOOP 风格的恢复分（Recovery）、负荷（Strain）、睡眠需求，并做饮食记录和减重分析
- 手机优先的网页 + PWA 展示，自己一个人用
- 算法说明见 [docs/algorithms.md](docs/algorithms.md)

## 现在的状态
- 阶段：已上线，持续迭代
- 进度和待办：见 [docs/progress.md](docs/progress.md)
- 跑在哪里：家庭 NAS 上的容器（部署见 [docs/deploy.md](docs/deploy.md)）

## 怎么跑
```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy src
```

## 文档
- 项目规则（Claude Code / Codex 共用）：[AGENTS.md](AGENTS.md)
- 架构：[docs/architecture.md](docs/architecture.md)
- 界面设计稿：[docs/design/](docs/design/)
- 功能规格：[docs/specs/](docs/specs/)
- 决策记录：[docs/decisions/](docs/decisions/)
- 协作流程：[docs/workflow.md](docs/workflow.md)（由 [project-template](https://github.com/timtingwei/project-template) 维护）；本项目补充（数据隐私）见 [docs/workflow.local.md](docs/workflow.local.md)
