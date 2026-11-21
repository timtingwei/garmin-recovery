# 部署到家里的威联通 NAS

> 适用于：QNAP TS-464C + Container Station。全程在网页界面操作，**不需要 SSH**。
> 前提：deploy-nas 功能已经合并到 main，GitHub 上已经自动构建出镜像（仓库的 Actions 页面显示绿色 ✓）。

部署完成后，家里的手机和电脑用浏览器打开 **http://192.168.88.252:8787** 就能使用。
只能在家里的 Wi-Fi 下访问（见 ADR-005）。

---

## 第一次部署

### 第 1 步：在 GitHub 上创建一个只读令牌（约 2 分钟）
NAS 要从你的 GitHub 私有镜像仓库拉取镜像，需要一个只能读取镜像的令牌。

1. 打开 https://github.com/settings/tokens ，选 **Tokens (classic) → Generate new token (classic)**
2. Note 填 `qnap-pull`，Expiration 选 **No expiration**（或一年，到期后重新生成）
3. 权限**只勾 `read:packages`**，其他都不勾
4. 点 Generate，复制生成的令牌（`ghp_` 开头）。**这个页面关掉后就看不到了**，先暂存在安全的地方

### 第 2 步：在 Container Station 登记 GitHub 镜像仓库
1. 打开 Container Station → **镜像**（或"注册表/Registry"）→ 添加 Registry 服务器
2. 名称：`garmin-recovery`；网址：**`https://ghcr.io`**（必须带 `https://`，否则输入框变红、"新增"按钮是灰的）；
   用户名：`timtingwei`；密码：第 1 步的令牌（`ghp_` 开头，不是 GitHub 登录密码）
3. **不要勾选"设为默认"**（否则其他容器也会默认从 GitHub 拉镜像）；"信任 SSL 签署凭证"不需要勾选
4. 点"测试"，连接成功后点"新增"

### 第 3 步：创建数据目录
用 File Station 在 `Container` 共享文件夹下新建文件夹 **`garmin-recovery`**，
完整路径是 `/share/Container/garmin-recovery`（和你的 mt_photos 放在一起）。

### 第 4 步：创建应用
Container Station → **应用程序 → 创建**，名称填 `garmin-recovery`，粘贴下面的内容：

```yaml
services:
  garmin-recovery:
    image: ghcr.io/timtingwei/garmin-recovery:latest
    ports: ["8787:8000"]
    volumes: ["/share/Container/garmin-recovery:/data"]
    environment:
      TZ: Asia/Shanghai
      GARMIN_DB_PATH: /data/garmin.db
      GARMIN_TOKEN_DIR: /data/tokens
      WEB_COOKIE_SECURE: "0"
    restart: unless-stopped
```
点创建。等状态变成"运行中"后，浏览器打开 http://192.168.88.252:8787 应该能看到登录页。

### 第 5 步：迁移已有的数据（你的一年历史）
1. 把开发服务器上的 `~/garmin-recovery/data/raw/me/` 整个文件夹，复制到 NAS 的
   `/share/Container/garmin-recovery/raw/me/`（用 File Station 上传，或通过 SMB 拷贝）
2. 在 Container Station 里打开 `garmin-recovery` 容器 → **终端**（执行 `/bin/sh`），依次输入：
   ```sh
   garmin-recovery account add me --region cn --tz Asia/Shanghai
   garmin-recovery import-raw me /data/raw/me
   ```
   看到"✓ me: 导入 xxxx 个文件"就成功了

### 第 6 步：登录 Garmin（每个账号一次，由本人输入密码）
在同一个容器终端里：
```sh
garmin-recovery login me
```
按提示输入 Garmin 中国区的账号和密码（输入密码时屏幕上不显示）。看到"✓ 登录成功"即可。
之后容器会每天 9:00 和 21:00 自动同步，不需要再输密码。

### 第 7 步：创建网页登录账号
```sh
garmin-recovery user add 你的用户名 --account me --admin
```
按提示设置网页登录密码（输两次）。`--admin` 让你能在"我的"页看到全家人的同步状态（看不到别人的健康数据）。

### 第 8 步：添加家人
家人的 Garmin 也是中国区账号。在容器终端里：
```sh
garmin-recovery account add wife --region cn --tz Asia/Shanghai
garmin-recovery login wife            # 请她本人输入 Garmin 密码
garmin-recovery backfill wife --days 365    # 补拉一年历史，大约 1.5 小时
garmin-recovery user add 她的用户名 --account wife
```
> 补拉需要较长时间。如果终端会话断开会中断，没关系：重新运行同一条 backfill 命令会从中断处继续。

### 第 9 步：在手机上添加到主屏幕
- iPhone：Safari 打开 http://192.168.88.252:8787 → 分享 → 添加到主屏幕
- 安卓：Chrome 打开 → 菜单 → 添加到主屏幕

---

## 日常维护

### 更新到新版本
每次有新功能合并到 main，GitHub 会自动构建新镜像。在 Container Station 里：
**应用程序 → garmin-recovery → 拉取最新镜像并重新创建**（不同版本的 Container Station 叫法略有不同）。
数据在 `/share/Container/garmin-recovery`，重建容器不会丢失。

### 回滚到旧版本
把应用配置里的 `:latest` 改成 GitHub 仓库 Packages 页面上列出的某个 `sha-xxxxxxx` 标签，重新创建。

### Garmin 登录失效
"我的"页会显示"认证失效"。在容器终端里重新运行 `garmin-recovery login <账号>` 即可。

### 备份
- 程序每天自动备份数据库到 `/share/Container/garmin-recovery/backups/`，保留 14 份
- 建议在威联通的快照或 Hybrid Backup Sync 里，把整个 `garmin-recovery` 文件夹加入备份

### 查看状态
容器终端里运行 `garmin-recovery status`，可以看到每个账号的数据覆盖范围和最近一次同步结果。
