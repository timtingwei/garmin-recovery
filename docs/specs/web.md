# 规格：网页、登录与 API（web）

- 状态：已完成（2026-11-21，PR #10 #12），部署细节见 ADR-005 和 docs/specs/deploy-nas.md
- 分支：feat/web
- 依赖：ingest-garmin（已合并）、metrics（指标）；饮食页的数据接口在 nutrition-weight 规格
- 相关：ADR-001（Web + PWA）、ADR-003（多用户）、ADR-004（技术栈）
- 设计依据：**docs/design/ui-mockup.html**（已和用户确认的样稿，正式界面以它为准）

## 目标
家庭成员各自登录，在手机或电脑上查看自己的恢复、负荷、睡眠、趋势和运动；界面与样稿一致。

## 非目标
- 不做注册页：账号由管理员在服务器上用命令创建
- 不做推送通知、不做离线查看健康数据
- 饮食记录和体重录入的接口与交互放在 nutrition-weight 规格（本规格只放饮食页的外壳和导航）
- 不做 HTTPS：部署在家庭局域网，用 http://192.168.88.252:<端口> 访问（ADR-005）

## 与 nutrition-weight 的范围划分（2026-11-21，Lead 决定）
web 先于 nutrition-weight 开发。为了让每个 PR 都能独立测试：
- **本 PR 不包含**：趋势的 `kcal`、`weight` 两种 metric，今日页的热量环和热量卡片，饮食页的内容
- 本 PR 中：`/api/trends?metric=kcal|weight` 返回 422（`metric_not_available`）；`/api/today` 的 `energy` 字段为 null；
  前端在这三处显示"饮食功能即将上线"
- nutrition-weight PR 负责补上这三处，并把对应的验收标准一起完成
- 本规格中 kcal、weight 相关的验收标准移到 nutrition-weight 验收

## 用户与登录
- **网页用户**和 **Garmin 账号**分开：`web_user` 表关联一个 `garmin_account`（ADR-003）
- 管理员命令：
  ```
  garmin-recovery user add <用户名> --account <Garmin 账号名> [--display-name 名字]   # 交互输入密码两次
  garmin-recovery user passwd <用户名>
  garmin-recovery user list
  ```
- 密码用 argon2 哈希；会话是 32 字节随机 token，存数据库（只存 token 的 SHA-256），
  cookie：`HttpOnly`、`SameSite=Lax`、`Path=/`，配置 `WEB_COOKIE_SECURE=1` 时加 `Secure`；有效期 30 天，每次访问续期
- 登录失败：同一用户名 15 分钟内连续失败 5 次，锁定 15 分钟；错误提示不区分"用户不存在"和"密码错误"
- **所有 API 只用会话里的用户来确定 account_id**，不接受客户端传入 account_id 或用户 ID

## 每人的设置（`web_user` 表的字段）
| 字段 | 取值 | 默认 |
|---|---|---|
| display_name | 文本 | 用户名 |
| default_page | today / trend / food / sport / me | today |
| style | clean（清爽，跟随系统浅色/深色）/ night（暗夜，始终深色） | clean |
| show_food | 是否显示饮食页和今日页的热量环 | true |
| show_recovery | 是否显示恢复与负荷相关内容 | true |
| base_sleep_hours | 基础睡眠需求 | 7.5 |

风格保存在服务器上（不是浏览器本地），同一个人换手机、换电脑看到的风格一致。

## API
所有接口返回 JSON；未登录返回 401；日期一律是账号时区的本地日期 `YYYY-MM-DD`。

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | /api/login | `{username, password}` → 设置 cookie，返回 me |
| POST | /api/logout | 删除会话 |
| GET | /api/me | 显示名、设置、Garmin 账号状态（区域、设备、最近一次同步时间和结果、数据覆盖范围） |
| PATCH | /api/me/settings | 修改上表中的设置；校验取值 |
| GET | /api/today?date= | 默认今天。返回 metrics 的 DailySummary（恢复、负荷、睡眠、当天运动、消耗）+ 热量环所需数据（见 nutrition-weight） |
| GET | /api/trends?metric=&days= | metric ∈ recovery / hrv / rhr / sleep / strain / kcal / weight / activity_days；days ∈ 7 / 30 / 90。返回每天的数值和该区间的汇总（与样稿汇总卡片一致） |
| GET | /api/activities?before=&limit= | 运动列表，按开始时间倒序，分页（默认 30 条） |
| GET | /api/family/status | 仅管理员：每个成员的显示名、Garmin 区域、最近同步时间和结果、token 是否失效（不含健康数据） |
| GET | /api/activities/{id} | 运动详情：时长、距离、消耗、平均/最大心率、训练效果、心率区间、设备、负荷贡献；不属于本人返回 404 |

## 趋势页汇总的定义（替代样稿里写死的数值）
区间 = 所选 days 天，到今天为止（含今天）。"有值的天"= 该指标当天不为 None。
| metric | 每天的值 | 汇总 |
|---|---|---|
| recovery | 当天恢复分 | 平均（有值的天）；绿色天数；红色天数 |
| hrv | 当天夜间 HRV | 平均；**基线范围 = 今天的个人基线**（exp(均值 ± 1 标准差)，基线建立中时显示"建立中"）；**低于基线天数 = 逐日用当天自己的滚动基线判断**（HRV < exp(当天基线均值 − 1 标准差)），基线为 None 的天不计入，并返回参与判断的天数 |
| rhr | 当天静息心率 | 平均、最低、最高 |
| sleep | 当天睡眠小时数（醒来那天的日期 = 前一晚的睡眠） | 平均；不足 7 小时的天数；累计睡眠债 = Σ max(0, 基础睡眠需求 − 当晚实际睡眠)。与 metrics 第一版睡眠债的口径一致：每晚的需求都用用户的基础睡眠需求（base_sleep_hours），不用 DailySummary 里的"今晚需求" |
| strain | 当天负荷 | 平均；≥ 14 的天数；最高 |
| kcal | 摄入、消耗、缺口 | 见 nutrition-weight：平均摄入、平均消耗、平均缺口、理论减重（只算完整天）、漏记天数 |
| weight | 称重值、趋势值 | 当前趋势值；区间变化 = 最后趋势值 − 第一个趋势值；每周速度 = 区间变化 / 天数 × 7 |
| activity_days | 当天运动的总时长和消耗 | 运动天数、总时长、总消耗、每周平均运动天数 |

## 前端
- 文件放在 `src/garmin_recovery/web/static/`：`index.html`、`app.css`（样稿的 CSS 和两套风格 token）、
  `app.js`（路由和状态）、`api.js`（所有请求）、`charts.js`（样稿里的 SVG 图表函数）、`pages/<页面>.js`
- 页面模块约定：`export function render(state, data): string`
- 路由用 `#today`、`#trend` 这类 hash；登录后进入用户的 default_page
- 未登录时显示登录页；会话失效（401）时回到登录页
- 5 个页面的内容、排版（手机底部导航 / 电脑左侧导航，断点 900px）、两种风格，**与样稿一致**；
  "我的"页的风格和默认页面改为调用 PATCH /api/me/settings
- show_food=false 时隐藏饮食页导航、今日页热量环和热量卡片、趋势页的热量和体重图表
- 数据为 None 时显示原因（例如"基线建立中，还需 5 天数据"、"昨晚没有 HRV 数据"），不显示 0
- PWA：`manifest.webmanifest`（名称、图标、主题色）+ iOS 的 `apple-mobile-web-app-capable` 等 meta，支持"添加到主屏幕"后全屏打开。
  局域网 http 下浏览器不运行 service worker，所以本期不做 `sw.js`（以后改为 https 访问时再加，只缓存静态文件，不缓存 /api/）

## 运行
```
garmin-recovery serve [--host 127.0.0.1] [--port 8000]
```
默认只监听本机；对外访问通过部署规格处理。

## 规格缺口决议（2026-11-21，Tester 提出，Lead 决定）
1. 运动距离：activity 表目前没有距离字段。详情接口保留 `distance_m` 键，本 PR 为 null；
   在 ingest 中补存距离另开 Issue 处理（原始 JSON 里有 `distance`，补上后 rebuild 即可）
2. 分页：`before` 是上一页最后一项的 start_utc，返回严格早于它的运动；`limit` 范围 1–100，默认 30
3. base_sleep_hours 合法范围 (0, 24]；display_name 去掉首尾空格后不能为空，最长 40 个字符
4. 锁定期间的登录尝试不延长锁定时间（从第 5 次失败起算 15 分钟）
5. 不存在的用户名同样计数和锁定，保证响应不暴露"用户是否存在"
6. 会话表存 SHA-256(cookie 值的 UTF-8 字节) 的十六进制字符串
7. /api/me、/api/today、/api/trends、/api/activities、/api/family/status 的 JSON 结构以 Tester 的测试为准
   （/api/today 为 DailySummary 的 dataclasses.asdict 结果 + `energy`；trends 的 summary 键名为 snake_case 英文）
8. 静态文件：`/` 返回 index.html，其余静态文件在 `/static/` 下
9. 未登录访问 /api/logout 同样返回 401；不存在的 /api 路径返回 401 或 404
10. /api/family/status 包含所有成员（包括管理员自己）

## 后续修改第 1 轮（2026-11-21）
### 用户提出的界面需求
1. **趋势图显示数值**：鼠标悬停在柱子、折线点或日历格子上时，显示"日期 + 数值 + 单位"的提示；
   手机上点一下显示，点空白处或别的点切换。折线图按"列"响应，不必精确指到点上
2. **今日页切换日期**：页面右上角提供"前日 ｜ 昨日 ｜ 今天"三个选项，默认今天；
   切换后整页（环、详情卡片）显示那一天的数据（`/api/today?date=`）。"今天"按账号时区

### Codex 审查 PR #10 的意见（Lead 决定，全部接受）
3. **[P1] 换人登录不能看到上一个人的数据**：登录、退出、会话失效时，前端清空所有与账号有关的缓存
   （今日、趋势、运动、家庭状态）；登录前发出、登录后才返回的请求结果必须丢弃
4. **[P2] 设置里的 null**：PATCH /api/me/settings 中任何字段显式传 null 返回 422，不修改任何设置
5. **[P2] cookie 续期**：每个通过认证的 /api/* 响应都重新下发 session cookie（Max-Age 30 天，属性与登录时相同）；
   logout 的响应仍然删除 cookie

### 最终验收发现（Tester，Lead 决定）
6. `/api/health` 不需要登录，只返回 `{"status": "ok"}`，供 Docker 健康检查使用（补进规格）
7. 前端插入 innerHTML 的所有外部字符串（包括 Garmin 返回的运动类型、错误信息）必须先转义
8. 登录限流的内存记录定期清理过期条目

## 验收标准
- [ ] 用户管理：`user add` 创建的用户能登录；密码以 argon2 哈希存储，数据库里没有明文
- [ ] 登录：成功设置 HttpOnly + SameSite=Lax 的 cookie；配置 WEB_COOKIE_SECURE=1 时带 Secure
- [ ] 登录：用户不存在和密码错误返回同样的错误信息和状态码
- [ ] 登录：连续失败 5 次后锁定 15 分钟，锁定期间正确密码也无法登录；锁定过期后恢复
- [ ] 会话：数据库只存 token 哈希；logout 后 cookie 失效；过期会话返回 401
- [ ] 隔离：用户 A 的会话无法读取用户 B 的任何数据（today、trends、activities、activity 详情逐个验证）；
      带 account_id 之类的参数会被忽略
- [ ] 所有 /api/（除 login）未登录返回 401
- [ ] 设置：PATCH 只接受上表字段和合法取值，非法值返回 422；修改后 /api/me 返回新值
- [ ] today：返回结构与 metrics 的 DailySummary 一致；指标为 None 时带原因
- [ ] trends：8 种 metric × 3 种 days 都能返回；每天一项；汇总按上方「趋势页汇总的定义」计算，用 fixture 数据库给出确定的期望值
- [ ] trends（sleep）：累计睡眠债用基础睡眠需求计算；某天负荷很高不影响前一晚的睡眠债
- [ ] trends（hrv）：个人基线在区间内发生变化时，"低于基线天数"按每天自己的基线计算；基线为 None 的天不计入
- [ ] activities：分页正确；详情包含心率区间和负荷贡献；别人的运动 ID 返回 404
- [ ] 日期：today 和 trends 按账号时区计算"今天"（复用 sync.local_today）
- [ ] 前端：静态文件可访问；index.html 不需要登录即可加载（登录页在前端渲染）
- [ ] 前端：手机宽度（400px）和电脑宽度（1280px）下页面不出现横向滚动（用 Playwright 截图检查，作为冒烟测试，不进 CI）
- [ ] 日志里不出现密码、会话 token、cookie
- [ ] 设置 PATCH 中任一字段为 null 返回 422，设置保持不变
- [ ] 通过认证的 /api/* 响应带有续期的 session cookie（Max-Age 30 天、HttpOnly、SameSite=Lax）；logout 响应删除 cookie；
      30 天内持续访问的浏览器（使用响应下发的 cookie）不会被要求重新登录
- [ ] 管理员接口只返回其他成员的同步状态字段，不包含任何健康数据；非管理员访问返回 403

## 已决定的问题（2026-11-21）
1. 部署：家里 NAS 的 Docker，局域网 http 访问（用户决定，见 ADR-005、deploy-nas 规格）
2. 管理员可以查看所有人的**同步状态**（最近同步时间、结果、token 是否失效），看不到任何健康数据。
   `web_user` 增加 `is_admin` 字段，`user add --admin` 设置；"我的"页的家庭成员卡片只对管理员显示其他人的状态。
   （Lead 按推荐做法先写入，用户可在审核时修改）
