# ADR-005：部署在家里 NAS 的 Docker，局域网 http 访问

- 日期：2026-11-21
- 状态：已采纳（用户决定）

## 背景
ADR-001 定了"自托管 Web"。用户决定部署在家里的 NAS 上，用 Docker 运行，
家人通过 `http://192.168.88.252:<端口>` 访问。

## 决定
- 一个 Docker 镜像同时运行 Web 服务和定时同步（两个进程，见 deploy-nas 规格）
- 数据（SQLite 数据库、原始数据、Garmin token）全部放在挂载到 NAS 的数据卷里，容器可以随时重建
- 局域网 http，不做 HTTPS

## 后果
- **只能在家庭局域网内访问**。以后需要在外面访问时，推荐在 NAS 上装 Tailscale（不改应用代码），
  不推荐直接把端口暴露到公网
- **登录 cookie 不带 Secure**（WEB_COOKIE_SECURE=0）。局域网内密码以明文传输，家庭网络可以接受
- **浏览器只在 https 下运行 service worker**：本期不做离线外壳；"添加到主屏幕"在 iOS 上仍可全屏打开
- 现有数据要从开发服务器迁移到 NAS 的数据卷（deploy-nas 规格里给出步骤）
- 改为 https 访问时（例如 Tailscale 的 HTTPS 证书），需要打开 WEB_COOKIE_SECURE 并补上 service worker
