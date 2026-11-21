# 部署到家里的威联通 NAS

> 适用于：QNAP TS-464C + Container Station。全程在网页界面操作，**不需要 SSH**。
> 前提：deploy-nas 功能已经合并到 main，GitHub 上已经自动构建出镜像（仓库的 Actions 页面显示绿色 ✓）。
>
> 镜像同时推送到两个地方（ADR-007）：
> - **阿里云（国内，推荐）**：`crpi-3sy2r1sh2xx12tuw.cn-hangzhou.personal.cr.aliyuncs.com/timtingwei/garmin-recovery`
> - GitHub（海外，备选；国内拉取很慢）：`ghcr.io/timtingwei/garmin-recovery`

部署完成后，家里的手机和电脑用浏览器打开 **http://192.168.88.252:8787** 就能使用。
只能在家里的 Wi-Fi 下访问（见 ADR-005）。

---

## 第一次部署

### 第 1 步：确认阿里云镜像仓库的拉取密码
在阿里云"容器镜像服务 → 个人实例 → 访问凭证"里设置过**固定密码**（GitHub 推送和 NAS 拉取都用它）。
用户名是该页面登录命令里 `--username=` 后面的那一串。

### 第 2 步：在 Container Station 登记阿里云镜像仓库
1. 打开 Container Station → **镜像**（或"注册表/Registry"）→ 添加 Registry 服务器
2. 名称：`aliyun`；网址：**`https://crpi-3sy2r1sh2xx12tuw.cn-hangzhou.personal.cr.aliyuncs.com`**（必须带 `https://`，用"公网"地址，不要用 `-vpc` 的专有网络地址）；
   用户名、密码：第 1 步的阿里云用户名和固定密码
3. **不要勾选"设为默认"**；"信任 SSL 签署凭证"不需要勾选
4. 点"测试"，连接成功后点"新增"

> 备选：从 GitHub 拉取（国内很慢）时，网址填 `https://ghcr.io`，用户名 `timtingwei`，
> 密码是 GitHub 生成的只读令牌（https://github.com/settings/tokens → Tokens (classic)，只勾 `read:packages`）。

### 第 3 步：创建数据目录
用 File Station 在 `Container` 共享文件夹下新建文件夹 **`garmin-recovery`**，
完整路径是 `/share/Container/garmin-recovery`（和你的 mt_photos 放在一起）。

### 第 4 步：创建应用
Container Station → **应用程序 → 创建**，名称填 `garmin-recovery`，粘贴下面的内容：

```yaml
services:
  garmin-recovery:
    image: crpi-3sy2r1sh2xx12tuw.cn-hangzhou.personal.cr.aliyuncs.com/timtingwei/garmin-recovery:latest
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
把应用配置里的 `:latest` 改成某个 `sha-xxxxxxx` 标签（阿里云"镜像仓库 → garmin-recovery → 镜像版本"里能看到），重新创建。

### Garmin 登录失效
"我的"页会显示"认证失效"。在容器终端里重新运行 `garmin-recovery login <账号>` 即可。

### 备份
- 程序每天自动备份数据库到 `/share/Container/garmin-recovery/backups/`，保留 14 份
- 建议在威联通的快照或 Hybrid Backup Sync 里，把整个 `garmin-recovery` 文件夹加入备份

### 查看状态
容器终端里运行 `garmin-recovery status`，可以看到每个账号的数据覆盖范围和最近一次同步结果。
