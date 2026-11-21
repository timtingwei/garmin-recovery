# 规格：网页后续第 2 轮（同步可见、网页绑定 Garmin、家庭成员、改密码）

- 状态：草稿（待人审核）
- 来源：2026-11-21 用户在 NAS 部署后提出的改进，与 Lead 讨论后确定
- 依赖：web、deploy-nas（均已合并）
- 拆成两个 PR：**A**（小、先上线）和 **B**（功能大、安全审查重点）

## 目标
1. iPhone 上顶部内容不被刘海 / 灵动岛遮挡
2. 在"我的"页面看到同步规则、最近和下次同步时间，并能手动同步
3. 不进终端：在网页上绑定 Garmin 账号、补拉历史、添加家庭成员、修改自己的密码
4. 解决部署时遇到的"数据库被锁"和导入很慢的问题

## 非目标
- 在网页上修改同步时间（只显示；仍由环境变量 `SYNC_TIMES` 决定）
- 邀请链接、自助注册（家庭成员由管理员在网页上创建）
- 管理员重置他人密码（仍可用终端 `user passwd`）
- 删除家庭成员、解绑后删除数据
- HTTPS（仍按 ADR-005：局域网 http）

---

## PR A：iPhone 适配 + 同步状态与按钮 + 数据库并发

### A1. iPhone 安全区
- 手机排版：`.main` 顶部内边距 = `max(12px, env(safe-area-inset-top) + 8px)`；登录页同样处理
- 电脑排版不受影响（`env()` 在电脑上为 0）
- 页面顶部第一行可点的控件（如今日页的"前日 ｜ 昨日 ｜ 今天"）在 iPhone 上完全位于状态栏下方

### A2. 同步状态与"立即同步"
**同步锁**：同一个 Garmin 账号同一时间只能有一个同步任务（定时同步、手动同步、补拉历史共用一把锁）。
定时同步遇到某账号正在同步时跳过该账号，并写日志。

**API**
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /api/sync | `{schedule: ["09:00","21:00"], timezone, last: {finished_at, days_ok, days_failed, error} 或 null, next_at, running, cooldown_until}`；只返回本人账号 |
| POST | /api/sync | 后台启动本人账号的增量同步，返回 202 `{running: true}`；正在同步返回 409；距离上次**手动**同步不足 10 分钟返回 429（`cooldown_until`） |

- `next_at`：按 `SYNC_TIMES` 和 `TZ` 计算的下一次定时同步时间（UTC ISO 字符串）
- 手动同步使用与定时同步相同的逻辑（`sync_all` 里单个账号的那部分：按账号时区算"今天"、认证失效写 sync_log）
- 认证失效时 `last.error = "auth_expired"`，前端提示"需要重新登录 Garmin"（PR B 提供重新登录入口；PR A 中提示用终端 `login`）

**前端**（"我的 → Garmin 账号"卡片）
```
自动同步   每天 09:00、21:00（上海时间）
最近同步   今天 20:58 · 成功 4 天
下次同步   今天 21:00
           [ 立即同步 ]   ← 同步中显示"同步中…"并禁用；冷却期显示"xx:xx 后可再次同步"
```
同步完成后（轮询 /api/sync 直到 running = false），清空今日、趋势、运动的缓存并刷新。

### A3. 数据库并发与导入速度
- 打开数据库时启用 `PRAGMA journal_mode=WAL`、`PRAGMA busy_timeout=30000`、`PRAGMA synchronous=NORMAL`
- `import_raw_dir` 每 200 个文件合并为一个事务；提供进度回调；CLI `import-raw` 每 100 个文件打印一次进度
- 网页服务、定时同步、手动同步、终端命令同时访问数据库时，等待而不是 5 秒后报 `database is locked`

### PR A 实现约定（2026-11-21，Lead 补充，测试依赖这些接口）
- 新模块 `garmin_recovery.jobs`：
  ```python
  class SyncManager:
      def __init__(self, db_path: Path | str, source_factory: Callable[[Account], DataSource], *,
                   times: Sequence[time], tz: str, cooldown_s: int = 600,
                   now: Callable[[], datetime] = ..., executor: Callable[[Callable[[], None]], None] = <后台线程>): ...
      def status(self, account_id: int) -> dict        # GET /api/sync 的内容（不含 schedule 之外的其他账号信息）
      def start_manual(self, account_id: int) -> Literal["started", "running", "cooldown"]
      def run_scheduled(self) -> dict[str, SyncResult] # 定时任务调用：逐个账号同步，正在同步的账号跳过
      def try_lock(self, account_id: int) -> bool / unlock(account_id)   # 补拉（PR B）也用这把锁
  ```
  - 每次后台任务用**自己的** `Store(db_path)` 连接；测试可传 `db_path=":memory:"` 以外的临时文件路径
  - `executor` 供测试注入同步执行（`lambda fn: fn()`），默认用 daemon 线程
  - 冷却只针对手动同步：上次**手动**同步开始后 `cooldown_s` 秒内再次请求返回 "cooldown"
- `create_app(store, *, ..., sync_manager: SyncManager | None = None)`：为 None 时 /api/sync 的 GET 仍返回 schedule 等（按 `SYNC_TIMES`、`TZ` 环境变量），POST 返回 503 `sync_unavailable`；
  `run` 命令创建一个 SyncManager，同时交给 create_app 和调度线程使用（调度线程的任务改为 `manager.run_scheduled()` 后备份）
- Store：连接后执行 `PRAGMA journal_mode=WAL`、`PRAGMA busy_timeout=30000`、`PRAGMA synchronous=NORMAL`（`:memory:` 不支持 WAL 时忽略）；
  `sqlite3.connect(..., timeout=30)`
- `import_raw_dir(store, account_id, path, *, progress: Callable[[int, int], None] | None = None, batch: int = 200) -> int`：
  progress(已导入数, 总数) 至少在每批结束和全部完成时调用；结果与原来逐个导入完全一致

### PR A 规格缺口决议（2026-11-21，Tester 提出，Lead 决定）
1. SyncManager 增加 `sleep: Callable[[float], None] = time.sleep` 参数，传给 sync_account（测试注入，不真的等待）
2. `next_at` 按同步计划的时区（`TZ`）计算，`timezone` 字段即该时区（已更正验收标准）
3. 冷却从手动同步**开始**时起算 600 秒（已更正验收标准）
4. 同时满足"同步中"和"冷却中"时，返回 "running"（409）
5. 只保留 `sync_manager` 一种注入方式（已删除 `sync_source_factory` 等写法）
6. source_factory 抛出认证以外的异常时：记日志（只记异常类型）、写 sync_log（error = `source_error`）、释放锁，不向外抛
7. 定时任务跳过正在同步的账号时，记一条 warning 日志：`sync skipped: account <内部名> busy`

### PR A 验收标准
- [ ] 手机宽度 + 模拟 `safe-area-inset-top: 47px` 时，今日页日期切换按钮的顶部位于 47px 以下（Playwright 冒烟测试，不进 CI）
- [ ] GET /api/sync：字段齐全；`next_at` 在当天还有时刻时为当天、否则为次日（按同步计划的时区 `TZ`，与调度器一致）；只返回本人账号的 last
- [ ] POST /api/sync：首次 202；同步进行中 409；手动同步**开始**后 10 分钟内 429，10 分钟后可再次同步；冷却只针对手动同步
- [ ] 手动同步与定时同步互斥：持锁期间定时任务跳过该账号，不会同时运行
- [ ] 手动同步只同步本人账号；未登录 401
- [ ] 手动同步遇到认证失效：写 sync_log（error = auth_expired），GET /api/sync 反映出来
- [ ] 数据库连接为 WAL 模式；两个连接同时写入时，第二个等待而不是立即报错（busy_timeout）
- [ ] import_raw_dir：结果与之前一致（现有测试不变）；进度回调被调用；事务批量提交
- [ ] 日志不出现 Garmin 密码、token

---

## PR B：网页绑定 Garmin + 家庭成员 + 修改密码

### B1. 网页绑定 Garmin
**数据模型**
- `garmin_account` 增加 `garmin_user_id`（第一次绑定成功时从 Garmin 资料读取并保存）、`garmin_display_name`、`bound_at`
- 新建家庭成员时同时创建一个**未绑定**的 garmin_account：名称自动生成（如 `u<网页用户 id>`），区域默认 `cn`，时区默认 `Asia/Shanghai`，
  token 目录为默认的 `$GARMIN_TOKEN_DIR/<名称>`。界面上不显示这个名称

**流程**
1. "我的 → Garmin 账号 → 绑定 / 重新登录"：选区域（中国区 / 国际区，仅在没有任何数据时可改），输入 Garmin 账号和密码
2. 需要验证码时，返回 `mfa_required`，前端显示验证码输入框；服务器暂存登录状态 **5 分钟**，只对发起的网页用户有效
3. 登录成功：先把 token 写到临时位置，读取 Garmin 资料
   - 第一次绑定：保存 `garmin_user_id`，把 token 移到正式位置
   - 已绑定过：Garmin 用户 ID **必须相同**，否则返回 409 `different_garmin_user`，丢弃临时 token，原绑定不变
4. 成功后自动"测试连接"，显示 Garmin 昵称和设备名称
5. 提示"是否补拉历史数据"（30 / 90 / 365 天），后台运行，显示进度

**已有数据的老账号（Codex 审查 PR #22，P1）**
终端时代创建的账号（如 `me`）没有 `garmin_user_id`。网页第一次登录时**不能**因为字段为空就当成首次绑定：
- 先从该账号已保存的原始资料（raw_payload 中 kind = `profile` 或 `devices`）里读取原来的 Garmin 身份（用户 ID），
  与这次登录得到的身份比对：相同 → 保存 `garmin_user_id` 并更新 token；不同 → 409 `different_garmin_user`，不覆盖
- 账号已有任何健康数据、但从原始资料里读不出身份时 → 409 `identity_unverifiable`，不覆盖；
  提示管理员在终端用 `garmin-recovery login <账号>` 重新登录（终端登录成功后会补写 `garmin_user_id`）
- 账号没有任何数据时，才按"首次绑定"处理

**API**
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /api/garmin | `{bound, region, timezone, display_name, devices, bound_at, auth_expired, has_data}` |
| POST | /api/garmin/login | `{region?, username, password}` → `{status: "ok", ...}` 或 `{status: "mfa_required", login_id}` |
| POST | /api/garmin/mfa | `{login_id, code}` → `{status: "ok", ...}` |
| POST | /api/garmin/test | 用已保存的 token 读取一次资料：`{ok, display_name, devices}`；失效时 `{ok: false, reason: "auth_expired"}` |
| POST | /api/garmin/backfill | `{days: 30|90|365}` → 202；与同步共用一把锁，冲突时 409 |
| GET | /api/garmin/backfill | `{running, done_days, total_days, started_at, finished_at, error}` |

**安全与限制**
- Garmin 密码**只在内存里用于登录**，不写数据库、不写日志、不写文件；只保存 token
- 每个网页用户只能绑定**自己的** garmin_account；管理员也不能替别人绑定
- Garmin 登录限次：每个网页用户 10 分钟内最多 3 次（含验证码步骤失败），超过返回 429
- 登录在后台线程执行，不阻塞其他请求
- 错误信息只返回固定代码（`invalid_credentials`、`mfa_required`、`mfa_failed`、`rate_limited`、`different_garmin_user`、`garmin_unavailable`），不透传 Garmin 的原始消息
- 区域：已有任何健康数据后不能修改（422 `region_locked`），避免两个区的数据混在一起

**未绑定时的界面**：今日、趋势、运动页显示"还没有绑定 Garmin 账号"和"去绑定"按钮；饮食页正常可用

### B2. 管理员添加家庭成员
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /api/family/members | 仅管理员：`[{display_name, username, is_admin, bound, region}]`（不含健康数据） |
| POST | /api/family/members | 仅管理员：`{display_name, username, password}` → 创建网页用户 + 未绑定的 garmin_account |

- 用户名规则：3–32 个字符，小写字母、数字、下划线；重复返回 409
- 初始密码至少 8 个字符
- 界面："我的 → 家庭成员（仅管理员可见）→ 添加成员"，与现有的同步状态列表合并展示

### B3. 修改自己的登录密码
| 方法 | 路径 | 说明 |
|---|---|---|
| POST | /api/me/password | `{current_password, new_password}`；当前密码错误返回 401 `invalid_credentials`；新密码至少 8 个字符 |

- 修改成功后，**该用户的其他会话全部失效**，当前会话保留
- 当前密码错误计入登录限流（与登录共用 LoginLimiter），防止借此暴力猜密码
- 界面："我的 → 账号 → 修改密码"

### B4. 界面上隐藏内部账号名
- 所有界面只显示 Garmin 昵称（来自 Garmin 资料）和设备名称，不显示 `me`、`u3` 这类内部名称
- 终端命令仍然使用内部名称（`garmin-recovery status` 显示内部名称和 Garmin 昵称）

### PR B 实现约定（2026-11-22，Lead 补充，测试依赖这些接口）

**Garmin 登录客户端（新文件 `garmin_recovery/ingest/garmin_login.py`，测试注入假的实现，不访问网络）**
```python
@dataclass(frozen=True)
class GarminIdentity:
    user_id: str                 # Garmin 用户资料（get_user_profile）里的 id，转成字符串
    display_name: str | None     # Garmin 昵称（full_name，空时用 display_name）
    devices: list[str]           # 设备名称（productDisplayName）

class LoginError(Exception):
    def __init__(self, code: Literal["invalid_credentials", "mfa_failed", "garmin_unavailable"]): ...
    code: str                    # 异常消息只放 code，不带 Garmin 原始消息

class GarminLogin(Protocol):
    def login(self, region: str, username: str, password: str, tokenstore: str) -> object | None:
        """返回 None：登录完成，token 已写入 tokenstore 目录；返回非 None：需要验证码，返回值是暂存的登录状态"""
    def resume(self, region: str, mfa_state: object, code: str, tokenstore: str) -> None:
        """用验证码完成登录并把 token 写入 tokenstore；验证码错误抛 LoginError("mfa_failed")"""
    def identity(self, region: str, tokenstore: str) -> GarminIdentity:
        """用 tokenstore 里的 token 读取资料；token 无效抛 AuthExpired"""
```
- 真实实现 `GarminConnectLogin`（基于 garminconnect 的 `return_on_mfa=True` / `resume_login`）。Garmin 429 → `garmin_unavailable`；认证失败 → `invalid_credentials`
- `create_app(store, *, ..., sync_manager=None, garmin_login: GarminLogin | None = None)`：为 None 时 /api/garmin 的 login/mfa/test 返回 503 `garmin_unavailable`；
  `run` 命令传入 `GarminConnectLogin()`
- 登录、验证码、测试连接在线程里执行（`await asyncio.to_thread(...)`），HTTP 请求等待结果后返回（不需要轮询）

**数据模型**
- `garmin_account` 新增列：`garmin_user_id TEXT`、`garmin_display_name TEXT`、`garmin_devices TEXT`（JSON 数组）、`bound_at TEXT`。
  旧数据库启动时自动加列（`ALTER TABLE`），并把**已有账号**的 `bound_at` 设为 `created_at`（终端时代的账号视为已绑定）
- `Account` 增加对应字段 `garmin_user_id / garmin_display_name / garmin_devices: list[str] / bound_at`（都有默认值，不影响现有构造）
- `Store.set_garmin_identity(account_id, identity: GarminIdentity, bound_at: str) -> None`
- `Store.set_region(account_id, region) -> None`；`Store.has_data(account_id) -> bool`（raw_payload 或任何数据表有该账号的行）
- `Store.raw_garmin_user_id(account_id) -> str | None`：从 raw_payload（kind=`profile`，key=`latest`）的 `id` 读取；没有、或 id 不是正整数时返回 None。
  （devices 原始数据里没有用户 ID，只用 profile）
- 终端 `account add` 新建的账号 `bound_at` 为空；终端 `login` 成功后调用 `identity()` 并 `set_garmin_identity`（终端是管理员操作，不做身份比对）。
  CLI 通过模块级函数 `garmin_recovery.cli.make_garmin_login() -> GarminLogin` 获取客户端，测试用 monkeypatch 替换；
  交互输入仍由 `garmin_recovery.ingest.garmin.interactive_login` 负责
- "已绑定" = `bound_at` 非空

**绑定流程的判定顺序（POST /api/garmin/login 与 /api/garmin/mfa 完成登录后共用）**
1. token 写到临时目录 `<tokenstore>.pending-<随机串>`，调用 `identity()`
2. 账号已有 `garmin_user_id` → 必须相等，否则 409 `different_garmin_user`
3. 否则账号 `has_data` → 与 `raw_garmin_user_id` 比对：相等通过；不同 409 `different_garmin_user`；读不出 409 `identity_unverifiable`
4. 否则视为首次绑定
5. 通过：临时目录替换正式 tokenstore，`set_garmin_identity`，返回 `{status: "ok", display_name, devices}`；
   不通过：删除临时目录，正式 token 和数据库都不变
- 请求带 `region` 且与账号不同：`has_data` 为真 → 422 `region_locked`（在调用 Garmin 之前判断）；否则在**绑定成功后**才 `set_region`
- `login_id`：随机串，5 分钟有效，绑定发起的网页用户；过期、不存在、属于别人 → 404 `login_expired`；成功使用后作废
- 验证码错误：400 `mfa_failed`，login_id 仍然有效（可以重试，受限流约束）；密码错误：401 `invalid_credentials`；Garmin 不可用：503 `garmin_unavailable`
- 限流 `GarminLoginLimiter`：每个网页用户 10 分钟内 POST /api/garmin/login 和 /api/garmin/mfa **每次调用都计 1 次**（无论成败），
  第 4 次起 429 `rate_limited`（不调用 Garmin）。时间用 create_app 的 `now`
- 未绑定时 POST /api/garmin/test、/api/garmin/backfill、/api/sync 返回 409 `not_bound`

**补拉（复用 SyncManager 的锁）**
```python
SyncManager.start_backfill(account_id: int, days: int) -> Literal["started", "running"]
SyncManager.backfill_status(account_id: int) -> dict   # {running, done_days, total_days, started_at, finished_at, error}
```
- `backfill_account(..., progress: Callable[[int, int], None] | None = None)`：每处理完一天调用 progress(已完成天数, 总天数)
- 状态保存在内存（重启后为空：`running=false`，其他字段 null）；与手动 / 定时同步共用锁，冲突 409 `sync_running`
- `days` 只能是 30 / 90 / 365，否则 422 `invalid_days`

**家庭成员与密码**
- `UserStore.add_member(username, password, display_name) -> int`：同一事务里创建未绑定的 garmin_account（名称 `u<网页用户 id>`，
  `cn`、`Asia/Shanghai`、tokenstore = `default_tokenstore(名称)`）和网页用户
- 校验（API 层）：用户名 `^[a-z0-9_]{3,32}$` 否则 422 `invalid_username`；密码少于 8 个字符 422 `password_too_short`；
  显示名称去掉首尾空格后 1–20 个字符，否则 422 `invalid_display_name`；用户名已存在 409 `username_taken`
- `UserStore.change_password(user_id, new_password, keep_token: str) -> None`：更新哈希，并删除该用户除 keep_token 以外的所有会话
- POST /api/me/password：先查 LoginLimiter（按用户名），已锁定 → 429 `rate_limited`；当前密码错 → `limiter.fail` + 401 `invalid_credentials`；
  新密码太短 → 422 `password_too_short`；成功 → 204
- 错误响应统一为 `{"detail": "<代码>"}`（与现有接口一致）

**隐藏内部账号名**
- 网页 API 的任何响应都不包含 `garmin_account.name`；GET /api/garmin 的 `display_name` 是 Garmin 昵称，未绑定时为 null
- /api/family/status 与 /api/family/members 只显示网页用户的显示名称、用户名、Garmin 昵称
- 终端 `garmin-recovery status` 在内部名后显示 Garmin 昵称（有的话）

### PR B 规格缺口决议（2026-11-22，Tester 提出，Lead 决定）
1. 确认：`add_account` 新建的账号未绑定（`bound_at` 为空），POST /api/sync 返回 409 `not_bound`；PR A 测试里的 `mark_bound()` 补丁接受。
   定时同步 `run_scheduled` **跳过未绑定账号**（不写 sync_log，只记 debug 日志）
2. 同一个 Garmin 用户不能绑定到两个账号：`garmin_user_id` 已属于**其他** garmin_account → 409 `garmin_user_in_use`，临时 token 丢弃（在第 2 步之前判断）
3. 确认：POST /api/garmin/test 失效时 200 + `{ok: false, reason: "auth_expired"}`，并写一条 sync_log（error = `auth_expired`）
4. POST /api/family/members 成功返回 201 + `{username, display_name, is_admin: false, bound: false, region}`
5. 确认：GET /api/garmin 的 `auth_expired` 与 /api/me 相同（最近一条 sync_log 的 error）
6. 未绑定或没有设备信息时 `devices` 为 `[]`；`display_name` 没有昵称时为 null（绝不用内部名代替）
7. /api/family/status 每项新增字段 `garmin_display_name`（可为 null）和 `bound`
8. 校验顺序：
   - 家庭成员：非管理员 403 → 用户名 422 → 密码 422 → 显示名称 422 → 用户名重复 409
   - 改密码：已锁定 429 → 当前密码错 401 → 新密码太短 422
   - Garmin 登录：`region_locked`（422，不计入限流）→ 限流 429 → 调用 Garmin
   - 补拉：`invalid_days` 422 → `not_bound` 409 → `sync_running` 409
9. 确认：别人使用我的 login_id 不会让它作废；login_id 用 `secrets.token_urlsafe(24)`
10. 202 返回时 `running=true`、`total_days=days`、`done_days=0`、`started_at` 已有值；progress 可以多调一次 (0, n)
11. 用户名用 `re.fullmatch`
12. 显示名称保存去掉首尾空格后的值
13. 真实客户端的异常映射不做单元测试（由 Lead 冒烟验证）
14. `bound_at` 用系统 UTC 时间（create_app 的 `now` 时钟也可以，测试不断言）

### PR B 验收标准
- [ ] 绑定成功：保存 token 和 garmin_user_id；GET /api/garmin 显示已绑定、昵称、设备
- [ ] 验证码流程：mfa_required → 正确验证码成功；错误验证码 mfa_failed；login_id 5 分钟后失效；别的网页用户拿 login_id 无效
- [ ] 重新登录为**不同**的 Garmin 用户：409，原 token 和 garmin_user_id 不变
- [ ] 老账号（已有数据、没有 garmin_user_id）：raw profile 中的身份与登录身份相同 → 绑定成功并补写 garmin_user_id；不同 → 409，token 不变；
      raw 中读不出身份 → 409 identity_unverifiable，token 不变
- [ ] 终端 `login` 成功后补写 garmin_user_id
- [ ] Garmin 登录 10 分钟内第 4 次返回 429
- [ ] 密码不出现在数据库、日志、响应中；Garmin 原始错误消息不出现在响应中
- [ ] 有数据后修改区域 422 region_locked
- [ ] 补拉：202 后进度可查；与同步互斥（409）；完成后 finished_at 有值
- [ ] 测试中 Garmin 一律用假的登录客户端和数据源（不访问网络）
- [ ] 家庭成员：非管理员 403；创建后新用户能登录，Garmin 未绑定；用户名重复 409；规则不符 422
- [ ] 修改密码：当前密码错 401 且计入限流；新密码太短 422；成功后其他会话 401、当前会话仍可用；新密码可以登录
- [ ] 隔离：用户 A 不能查看或操作用户 B 的绑定、补拉、同步
- [ ] 界面上不出现内部账号名（Playwright 冒烟测试检查页面文字）

## 开放问题
（无。讨论中已确定：同步时间只显示；手动同步冷却 10 分钟；用管理员添加成员代替邀请链接；做修改密码）
