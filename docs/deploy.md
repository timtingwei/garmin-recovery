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
      # 拍照识别（可选，ADR-009）：不填则饮食页没有"拍照记录"按钮
      DASHSCOPE_API_KEY: "sk-这里换成你的百炼 API Key"
      # FOOD_VISION_MODEL: qwen3.8-flash   # 想换模型时取消注释并修改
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

### 第 8 步：添加家人（网页上操作）
1. 用管理员账号打开网页 →"我的"→"家庭成员"→"添加成员"，填显示名称、用户名和初始密码
2. 把用户名和初始密码告诉家人。她登录后在"我的"页：
   - "Garmin 账号"里**本人**输入 Garmin 账号和密码（需要验证码时按提示输入），绑定成功后选择补拉 365 天历史
   - "账号 → 修改密码"改成自己的密码

> 补拉在后台运行，大约 1.5 小时，可以关掉网页，进度在"我的"页查看。中断后再点一次"开始"会从中断处继续。
> 也可以继续用终端：`garmin-recovery account add` / `login` / `backfill` / `user add`。

### 第 9 步：在手机上添加到主屏幕
- iPhone：Safari 打开 http://192.168.88.252:8787 → 分享 → 添加到主屏幕
- 安卓：Chrome 打开 → 菜单 → 添加到主屏幕

---

## 日常维护

### 更新到新版本
每次有新功能合并到 main，GitHub 会自动构建新镜像。在 Container Station 2.x 里：
1. **镜像 → 提取**：Registry 选 `aliyun`，镜像名 `timtingwei/garmin-recovery`，版本 `latest`
2. 在容器列表里找到 **Docker 那一行**（不是上面灰色的应用程序那一行），点 ✕ 删除。
   弹窗里如果有"同时删除卷/数据"，**不要勾**
3. **创建 → 创建应用程序**，粘贴第 4 步的 YAML 重新创建（提示名称已存在时改名，例如 `garmin-recovery-2`）

数据在 `/share/Container/garmin-recovery`，重建容器不会丢失；网页账号、Garmin 登录都还在。

> 创建时报 `pull access denied ... repository does not exist`：先检查 YAML 里的标签，必须是 `:latest`（没有拼错、冒号后没有空格），并确认第 1 步已经提取成功。阿里云仓库是私有的，创建应用时不会带上 Registry 的账号密码，本地找不到对应标签就会被拒绝。

### 回滚到旧版本
把应用配置里的 `:latest` 改成某个 `sha-xxxxxxx` 标签（阿里云"镜像仓库 → garmin-recovery → 镜像版本"里能看到），重新创建。

### 拍照识别（可选）
1. 在阿里云百炼控制台（https://bailian.console.aliyun.com）创建 API Key，并在"费用中心"设置月度消费预警（如 20 元）
2. 把 Key 填进上面 YAML 的 `DASHSCOPE_API_KEY`，按"更新到新版本"的步骤重建容器
3. 饮食页出现"拍照记录"按钮即启用成功。照片只用于识别，不保存；每人每天最多识别 40 次
> 注意：Key 会出现在 Container Station 的应用配置里，只有能登录 NAS 管理界面的人能看到。

### Garmin 登录失效
"我的"页会显示"认证失效"。在容器终端里重新运行 `garmin-recovery login <账号>` 即可。

### 备份
- 程序每天自动备份数据库到 `/share/Container/garmin-recovery/backups/`，保留 14 份
- 建议在威联通的快照或 Hybrid Backup Sync 里，把整个 `garmin-recovery` 文件夹加入备份

### 查看状态
容器终端里运行 `garmin-recovery status`，可以看到每个账号的数据覆盖范围和最近一次同步结果。
