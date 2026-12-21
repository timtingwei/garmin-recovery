#!/bin/sh
# 为当前仓库创建工作流用的标签（见 docs/workflow.md）。重复运行是安全的（--force 会更新已有标签）。
set -e
gh label create stage:tests  --color 1d76db --description "Tester 写测试"       --force
gh label create stage:impl   --color 0e8a16 --description "Implementer 写实现"  --force
gh label create stage:review --color fbca04 --description "Codex 审查与修复"    --force
gh label create stage:verify --color 5319e7 --description "Tester 验收"         --force
gh label create stage:smoke  --color c5def5 --description "Lead 冒烟测试"       --force
gh label create stage:merge  --color 006b75 --description "等人合并"            --force
gh label create blocked      --color d93f0b --description "有争议，等人决定"    --force
