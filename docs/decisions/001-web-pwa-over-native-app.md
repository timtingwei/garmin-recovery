# ADR-001：做成自托管 Web 应用（PWA），不做原生 App

- 日期：2026-11-20
- 状态：已采纳

## 背景
项目需要定时从 Garmin Connect 拉取健康数据、计算恢复/负荷/睡眠指标，并在手机和电脑上查看。
开发主要靠 AI（Claude Code 写，Codex 审），两台电脑通过 GitHub 协作。

## 选项
1. **原生 App（iOS/Android）**
   - 优点：体验最好，可以后台同步、推送通知
   - 缺点：Garmin 数据库都是 Python 的，App 里很难直接用；上架需要开发者账号（iOS 每年 99 美元）和审核；
     两个平台要分别维护；AI 写移动端代码、调试真机的效率明显更低
2. **Python 后端 + Web 前端（PWA）**
   - 优点：直接复用 python-garminconnect 等库；服务器定时同步，手机不用常开；
     PWA 可以"添加到主屏幕"，用起来接近 App；只有一套代码；AI 擅长这类技术栈
   - 缺点：需要一台常开的机器（这台 Linux 服务器、NAS 或便宜的 VPS）；iOS 上 PWA 的推送能力有限
3. **纯本地脚本 + Jupyter/Grafana**
   - 优点：最快
   - 缺点：手机上看不方便，不像产品

## 决定
选方案 2：
- 后端：Python + FastAPI，定时任务每天同步 Garmin 数据，存 SQLite
- 前端：响应式网页 + PWA（手机优先），图表库待定
- 部署：自托管，只给自己访问（Tailscale 或带登录的反向代理），健康数据不出自己的机器

## 后果
- 架构分层不变：ingest → storage → metrics → report，report 层就是 Web
- 以后真需要原生 App，后端 API 可以直接复用
- 需要一台常开的机器跑同步任务
