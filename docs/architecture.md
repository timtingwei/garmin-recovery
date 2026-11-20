# 架构总览

> 状态：草稿。先完成市场调研和"是否自研"的决策，再填写本文件。

## 目标
- TBD

## 非目标
- TBD

## 模块划分
```
ingest/   数据获取（Garmin Connect 非官方 API / FIT 文件 / 官方导出包）
storage/  本地持久化（SQLite）
metrics/  指标计算：recovery、strain、sleep（纯函数）
report/   展示（CLI / Web 仪表盘，TBD）
```

## 数据流
Garmin 手表 → Garmin Connect 云端 → ingest → storage → metrics → report

## 关键风险
- Garmin Connect 没有面向个人的官方 API，非官方库可能随登录方式或接口变化而失效
- tactix Delta 属于 Fenix 6 平台：有夜间 HRV Status（固件 23.00+），没有 Training Readiness

## 相关决策
见 docs/decisions/
