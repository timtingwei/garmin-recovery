# ADR-007：镜像同时推送到阿里云容器镜像服务（国内拉取）

- 日期：2026-11-21
- 状态：已采纳（用户决定）

## 背景
NAS 在中国大陆，从 ghcr.io 拉取镜像极慢（实测 15 分钟约 16%）。以后每次更新版本都要重新拉取。
用户不打算给 NAS 配置代理。

## 选项
1. NAS 配置代理（用户的代理是机场订阅，需要局域网里有常开的代理客户端）——用户放弃
2. **GitHub Actions 同时推送到阿里云容器镜像服务个人版（免费），NAS 从阿里云拉取**
3. 在 NAS 上构建镜像——需要 SSH 和完整的构建环境，不符合"不用 SSH"的部署方式

## 决定
选方案 2。
- 仓库变量 `ALIYUN_REGISTRY`（如 `registry.cn-shanghai.aliyuncs.com`）、`ALIYUN_NAMESPACE`，
  仓库密钥 `ALIYUN_REGISTRY_USERNAME`、`ALIYUN_REGISTRY_PASSWORD`
- 这些都设置了时，push 到 main 后同时推送 `<ALIYUN_REGISTRY>/<ALIYUN_NAMESPACE>/garmin-recovery:latest` 和 `:sha-xxxxxxx`；
  没设置时行为与之前完全相同（只推 ghcr.io）
- 阿里云仓库设为**私有**，NAS 用阿里云的固定密码登录拉取
- ghcr.io 继续保留，作为备份和海外拉取

## 后果
- 部署文档的镜像地址改为阿里云地址；ghcr.io 写为备选
- GitHub Actions 运行在海外，推送到国内地域可能稍慢，但只影响 CI 时间，不影响 NAS

## 补充（2026-11-21）
第一次推送时阿里云个人版拒绝了 buildx 默认附带的构建证明清单
（`denied: unknown manifest class for application/vnd.oci.empty.v1+json`）。
构建步骤关闭 `provenance` 和 `sbom` 后，镜像本身不变，两处都能推送。
