# 规格：Garmin 数据获取与本地存储

- 状态：已完成（2026-11-21，PR #3）
- 分支：feat/ingest-garmin
- 相关决策：ADR-001（Web + PWA）、ADR-002（中国区 + python-garminconnect）、ADR-003（多用户）
- 已有数据：`scripts/backfill_raw.py` 已把原始 JSON 存在 data/raw/<账号>/，本模块要支持直接导入这些文件

## 目标
**一次性把后续三个指标需要的原始数据都拉到本地**，之后每天增量同步：

| 后续指标 | 需要的数据 | 本规格是否覆盖 |
|---|---|---|
| 恢复分（Recovery） | 夜间 HRV、静息心率、睡眠、呼吸频率 | ✅ |
| 负荷（Strain） | 全天心率曲线、运动记录（时长、心率、心率区间）、最大心率 | ✅ |
| 睡眠需求 / 睡眠表现 | 睡眠分期 + 前一天负荷 | ✅ |
| 参考对比 | Garmin 自己的 HRV 状态、Body Battery、压力、睡眠分 | ✅ |
| 卡路里与减重（家人） | 每日总消耗/活动/基础代谢卡路里、体重、饮食记录（如有） | ✅ |

**为什么现在就拉心率和运动数据**：补拉历史数据会受限流影响，比较慢。如果这次只拉恢复相关的数据，
以后做负荷时还要把一年的历史再补拉一遍。一次拉全，原始 JSON 都存下来，以后只需要重新解析。

## 非目标
- 不计算任何指标（下一份规格 metrics）
- 不做 Web 界面
- 不拉 GPS 轨迹和逐秒的运动明细（负荷用全天心率 + 运动心率区间就够了）
- 不做 Web 登录（Web 阶段单独写规格）；本模块只负责按账号同步数据

## 拉取的数据
| 类型 | 库方法 | 频率 | 关键字段 |
|---|---|---|---|
| HRV | `get_hrv_data(date)` | 每天 | `hrvSummary.lastNightAvg`、`weeklyAvg`、`status`、基线范围 |
| 每日统计 | `get_stats(date)` | 每天 | `restingHeartRate`、压力、Body Battery 最高/最低、步数、活动卡路里 |
| 睡眠 | `get_sleep_data(date)` | 每天 | `dailySleepDTO`：总时长、深睡/浅睡/REM/清醒、睡眠分、开始/结束（GMT）、平均呼吸频率 |
| 全天心率 | `get_heart_rates(date)` | 每天 | `heartRateValues`：[时间戳, 心率] 序列（约 2 分钟一个点） |
| 运动记录 | `get_activities_by_date(start, end)` | 按日期范围 | 运动 ID、类型、开始时间（GMT）、时长、平均/最大心率、Garmin 训练效果 |
| 运动心率区间 | `get_activity_hr_in_timezones(id)` | 每次运动一次 | 各心率区间的秒数 |
| 用户资料 | `get_user_profile()` | 每次同步一次 | 性别、出生年份、身高、最大心率设置（TRIMP 计算需要） |
| 体重 | `get_weigh_ins(start, end)` | 按日期范围 | 日期、体重、体脂（有体脂秤或手动记录时） |
| 饮食记录 | `get_nutrition_daily_food_log(date)` | 每天 | 摄入卡路里、三大营养素（需 Connect+ 订阅，中国区可能没有，拿不到就为空） |
| 设备 | `get_devices()` | 每次同步一次 | 设备 ID、型号 |

## 接口定义

### 配置
`.env`（不进 Git）只放全局配置：
```
GARMIN_DB_PATH=data/garmin.db
```
账号信息存在数据库的 `garmin_account` 表：名字、区域（cn/global）、时区、token 路径
（默认 `~/.garminconnect-<名字>`）。密码不保存，只在 `login` 时由本人交互输入一次。

### CLI
```
garmin-recovery account add <名字> --region cn --tz Asia/Shanghai
garmin-recovery login <名字>                 # 本人输入密码（支持验证码），保存 token
garmin-recovery sync [<名字>]                # 增量；不写名字则依次同步所有账号
garmin-recovery backfill <名字> --days 365    # 补拉历史，可中断续跑
garmin-recovery import-raw <名字> data/raw/<名字>   # 导入 backfill_raw.py 保存的原始 JSON
garmin-recovery status                       # 每个账号的数据覆盖范围、缺失天数、最近同步结果
```

### 模块
```
src/garmin_recovery/
  config.py          读取配置
  ingest/source.py   DataSource 协议：fetch_day(date)、fetch_activities(start, end)、
                     fetch_activity_zones(id)、fetch_profile()、list_devices()
  ingest/garmin.py   基于 python-garminconnect 的实现（唯一访问网络的地方）
  ingest/parse.py    原始 JSON -> 结构化记录（纯函数）
  storage/db.py      SQLite 建表、upsert、查询
  cli.py             命令入口
```

### 表结构
除 `garmin_account` 外，每张表都有 `account_id`，并且是主键的第一列。
```sql
garmin_account(id INTEGER PRIMARY KEY, name TEXT UNIQUE, region TEXT, timezone TEXT,
               tokenstore TEXT, created_at TEXT)

raw_payload(account_id, key TEXT, kind TEXT, json TEXT, fetched_at TEXT,
            PRIMARY KEY(account_id, key, kind))
  -- key 是日期（每日数据）、运动 ID 或日期范围

daily_hrv(account_id, day, last_night_avg REAL, weekly_avg REAL, status TEXT,
          baseline_low REAL, baseline_high REAL)
daily_sleep(account_id, day, start_utc TEXT, end_utc TEXT, total_s INT,
            deep_s INT, light_s INT, rem_s INT, awake_s INT, score INT, avg_resp REAL)
daily_stats(account_id, day, resting_hr INT, avg_stress INT,
            body_battery_max INT, body_battery_min INT, steps INT,
            total_kcal INT, active_kcal INT, bmr_kcal INT)
daily_nutrition(account_id, day, intake_kcal INT, protein_g REAL, fat_g REAL,
                carbs_g REAL, source TEXT)   -- source: garmin | manual
weigh_in(account_id, ts_utc, weight_kg REAL, body_fat_pct REAL, source TEXT)
hr_sample(account_id, ts_utc, bpm INT)
activity(account_id, id, day, type TEXT, start_utc TEXT, duration_s REAL,
         avg_hr INT, max_hr INT, kcal INT, aerobic_te REAL, anaerobic_te REAL, device_id TEXT)
activity_hr_zone(account_id, activity_id, zone INT, seconds REAL, low_bpm INT)
profile(account_id PRIMARY KEY, sex TEXT, birth_year INT, height_cm REAL,
        max_hr INT, updated_at TEXT)
sync_log(id INTEGER PRIMARY KEY, account_id, started_at TEXT, finished_at TEXT,
         days_ok INT, days_failed INT, error TEXT)
```
`day` 是**醒来那天**的本地日期，与 Garmin 的 calendarDate 一致。

## 接口细节（2026-11-21 Lead 补充，依据 tests/fixtures/structure/ 里的脱敏真实结构）

### 原始字段 → 表字段
| 表.字段 | 原始字段 | 说明 |
|---|---|---|
| daily_hrv.last_night_avg / weekly_avg / status | `hrvSummary.lastNightAvg` / `weeklyAvg` / `status` | 整个响应为 null 时不写行 |
| daily_hrv.baseline_low / baseline_high | `hrvSummary.baseline.balancedLow` / `balancedUpper` | |
| daily_sleep.start_utc / end_utc | `dailySleepDTO.sleepStartTimestampGMT` / `sleepEndTimestampGMT` | **毫秒时间戳**，转成 UTC ISO 8601（`2026-11-19T14:05:00Z`） |
| daily_sleep.total_s / deep_s / light_s / rem_s / awake_s | `sleepTimeSeconds` / `deepSleepSeconds` / `lightSleepSeconds` / `remSleepSeconds` / `awakeSleepSeconds` | `sleepTimeSeconds` 为 null 时不写行 |
| daily_sleep.score / avg_resp | `sleepScores.overall.value` / `averageRespirationValue` | |
| daily_stats.resting_hr / avg_stress | `restingHeartRate` / `averageStressLevel` | stress 为负数（-1、-2 表示无数据）时存 NULL |
| daily_stats.body_battery_max / min | `bodyBatteryHighestValue` / `bodyBatteryLowestValue` | |
| daily_stats.steps / total_kcal / active_kcal / bmr_kcal | `totalSteps` / `totalKilocalories` / `activeKilocalories` / `bmrKilocalories` | |
| hr_sample.ts_utc / bpm | `heartRateValues` 的每一项 `[毫秒时间戳, bpm或null]` | bpm 为 null 的点跳过 |
| activity.* | `activityId`、`activityType.typeKey`、`startTimeGMT`（"YYYY-MM-DD HH:MM:SS"，UTC）、`duration`（秒）、`averageHR`、`maxHR`、`calories`、`aerobicTrainingEffect`、`anaerobicTrainingEffect`、`deviceId` | activity.day = startTimeGMT 换算到账号时区后的日期 |
| activity_hr_zone.* | 列表项的 `zoneNumber`、`secsInZone`、`zoneLowBoundary` | |
| profile.sex / birth_year / height_cm | `userData.gender`、`userData.birthDate` 的年份、`userData.height` | **原始数据里没有最大心率**，profile.max_hr 暂时为 NULL，由 metrics 阶段估算 |
| weigh_in | `dailyWeightSummaries[].allWeightMetrics[]`：`timestampGMT`（毫秒）、`weight`（**克**）、`bodyFat` | 本人账号没有体重记录，结构**未经实测**，等家人账号的数据验证；解析不了的条目跳过并计数 |
| daily_nutrition | 本期**只存原始 JSON，不解析** | 实测 `mealDetails`、`loggedFoodsWithServingSizes` 都是空列表；摄入数据改由 nutrition-weight 规格的手动记录提供 |

### Python 接口（测试只能依赖这些）
```python
# garmin_recovery/ingest/source.py
class AuthExpired(Exception): ...        # token 失效且无法续期
class RateLimited(Exception): ...        # 429

DAILY_KINDS = ("hrv", "stats", "sleep", "heart_rates", "nutrition")

class DataSource(Protocol):
    def fetch_daily(self, kind: str, day: date) -> Any: ...            # 原始 JSON，无数据时返回 None
    def fetch_activities(self, start: date, end: date) -> list[dict]: ...
    def fetch_activity_zones(self, activity_id: str) -> Any: ...
    def fetch_weigh_ins(self, start: date, end: date) -> Any: ...
    def fetch_profile(self) -> Any: ...
    def fetch_devices(self) -> Any: ...

# garmin_recovery/ingest/parse.py —— 纯函数，输入原始 JSON，输出 dataclass；
# dataclass 字段名与表字段一致（不含 account_id）。无数据返回 None 或 []
parse_hrv(day: date, raw) -> HrvRow | None
parse_sleep(day: date, raw) -> SleepRow | None
parse_stats(day: date, raw) -> StatsRow | None
parse_heart_rates(raw) -> list[HrSample]
parse_activities(raw, tz: str) -> list[ActivityRow]
parse_hr_zones(activity_id: str, raw) -> list[HrZoneRow]
parse_weigh_ins(raw) -> list[WeighInRow]
parse_profile(raw) -> ProfileRow | None

# garmin_recovery/storage/db.py
class Store:
    def __init__(self, path: str | Path): ...                  # ":memory:" 可用于测试
    def add_account(self, name, region, timezone, tokenstore=None) -> int: ...
    def get_account(self, name) -> Account | None: ...
    def list_accounts(self) -> list[Account]: ...
    def save_raw(self, account_id, kind, key, payload) -> None: ...
    def iter_raw(self, account_id) -> Iterator[tuple[str, str, Any]]: ...   # (kind, key, payload)
    def upsert(self, account_id, rows: Sequence[Row]) -> None: ...          # 按行类型写入对应表
    def query(self, account_id, table: str, start: date | None = None,
              end: date | None = None) -> list[dict]: ...
    def latest_day(self, account_id) -> date | None: ...       # 有原始每日数据的最后一天
    def has_raw(self, account_id, kind, key) -> bool: ...
    def log_sync(self, account_id, started_at, finished_at, days_ok, days_failed, error) -> None: ...
    def rebuild(self, account_id) -> None: ...                 # 清空该账号结构化表，从 raw 重建

# garmin_recovery/sync.py
@dataclass
class SyncResult: days_ok: int; days_failed: int; failed_days: list[date]; error: str | None

def sync_account(store, account_id, source: DataSource, today: date,
                 sleep: Callable[[float], None] = time.sleep) -> SyncResult  # 增量
def backfill_account(store, account_id, source, today: date, days: int,
                     sleep=time.sleep) -> SyncResult
def import_raw_dir(store, account_id, path: Path) -> int       # 返回导入的文件数，目录结构见 scripts/backfill_raw.py
```
- 限流和间隔：`sync` 层在每次调用 source 之前调用 `sleep(1.0)`；遇到 `RateLimited` 依次 `sleep(60)`、`sleep(120)`、`sleep(240)` 后重试，
  3 次重试都失败就停止并返回 error。测试通过注入假的 `sleep` 来验证，不真的等待
- `AuthExpired` 直接停止该账号的同步，返回 error="auth_expired"
- 运动记录按 28 天一块拉取；运动心率区间已有 raw 的不重复请求
- CLI（typer）只做参数解析，逻辑都在 sync.py 和 Store 里

### 规格缺口决议（2026-11-21，Tester 提出，Lead 决定）
1. dataclass 的 `day` 用 `datetime.date`；所有 `*_utc` 字段为字符串，格式 `YYYY-MM-DDTHH:MM:SSZ`
2. `Account` 字段：`id, name, region, timezone, tokenstore`
3. `query()` 返回 dict 列表，键 = 表字段；`start`/`end` 按 `day` 过滤且包含两端；
   没有 `day` 列的表（hr_sample、weigh_in、profile、sync_log）忽略日期参数，返回该账号全部行
4. `sync_account` / `backfill_account` 每次运行都写一行 sync_log（成功、失败、auth_expired 都写）
5. 补拉范围是 `today-(N-1)` 到 `today`；已有 raw 的旧日期跳过，最近 3 天（today、today-1、today-2）总是重拉；
   某一天任何每日数据（营养除外）抛出 RateLimited/AuthExpired 以外的异常，这一天算失败；正常跑完时 `days_ok + days_failed` = 请求的天数。
   因持续 429 或认证失效中途停止时（error 非空），未处理的天既不算成功也不算失败，所以总和会小于请求天数
6. **营养接口报错或为空不算失败**（营养是可选数据）。报错时不写 raw；返回空时照常保存 raw（避免补拉时反复请求）
7. 数据库为空时 `sync_account` 拉取最近 7 天
8. 非每日数据的 raw 命名：kind=`profile`/`devices` key=`latest`；kind=`activities`/`weigh_ins` key=`<开始日期>_<结束日期>`；
   kind=`activity_hr_zones` key=运动 ID。`import_raw_dir` 返回导入的 .json 文件数（不含日志）
9. 体重：解析不了的条目跳过，跳过的数量通过 logging 的 warning 输出；`weigh_in.source = "garmin"`
10. `ProfileRow.updated_at` = 解析时的 UTC 时间
11. .gitignore 增加 `.garminconnect*`（已加）

### 审查修复第 1 轮（2026-11-21，Codex 在 PR #3 提出，Lead 决定）
1. **重新拉取时撤销失效记录**：同一 (kind, key) 的原始数据被新数据覆盖时，先删除旧原始数据解析出的结构化行
   （按各表主键），再写入新数据解析出的行。例如某天心率点变成 null 后重新同步，该点从 hr_sample 中消失；
   某天睡眠响应变成 null 后，该天的 daily_sleep 行消失。只影响本账号
2. **rebuild 按抓取先后重放**：`raw_payload.fetched_at` 精确到微秒，`rebuild` 按 fetched_at 升序重放，
   后抓取的数据胜出（与在线同步的结果一致）。`iter_raw` 的顺序不做要求
3. **认证失败也写 sync_log**：新增 `sync.log_auth_failure(store, account_id) -> SyncResult`，
   写一行 error="auth_expired"、days_ok=0、days_failed=0 的 sync_log 并返回对应的 SyncResult；
   CLI 在 GarminSource 初始化时认证失败的路径调用它
4. **按账号时区计算"今天"**：新增 `sync.local_today(timezone: str, now: datetime | None = None) -> date`，
   返回 now（默认当前时间，必须带时区）在该时区下的日期；CLI 的 sync 和 backfill 对每个账号分别使用它
5. （Tester 提出的缺口，Lead 决定）运动从列表中消失时，它的 activity_hr_zone 行保留（按运动 ID 单独保存，
   metrics 阶段按 activity 表关联过滤）；`local_today` 收到不带时区的 now 时抛 ValueError；
   fetched_at 在同一个 Store 连接内严格递增，不会出现相同值

### 审查修复第 2 轮（2026-11-21，Codex 复审 PR #3 提出，Lead 决定）
1. **按日期范围拉取的数据是该范围的权威版本**：写入 kind=`activities` 或 `weigh_ins`、key=`<s>_<e>` 的原始数据时，
   先删除本账号在 [s, e] 内的已有记录，再写入这次解析出的记录。日期按账号时区判断：
   activity 用 `day` 字段，weigh_in 用 `ts_utc` 换算到账号时区后的日期
2. **rebuild 使用同一套规则**：清空结构化表后，按 fetched_at 升序逐条重放原始数据，每条都套用第 1 条规则。
   这样任意顺序的同步、补拉之后，在线结果与 rebuild 结果一致
3. activity_hr_zone 不受影响（沿用第 1 轮第 5 条的决定）
4. （Tester 提出的缺口，Lead 决定）返回结果中落在 [s, e] 之外的记录照常写入，不丢数据；
   范围按账号本地日期判断，与真实 Garmin 接口按本地日期筛选运动的行为一致

### 审查修复第 3 轮（2026-11-21，Codex 第 3 次审查 PR #3 提出，Lead 决定）
1. **范围型数据不做"按旧数据主键撤销"**：activities、weigh_ins 覆盖旧原始数据时，只按第 2 轮第 1 条删除
   [s, e] 内的当前记录，不再删除旧数据里出现过、但现在已经移到范围之外的记录
   （例如运动日期被修正到另一个范围）。第 1 轮第 1 条的撤销规则只用于每日数据和 activity_hr_zones
2. **import_raw_dir 按抓取先后导入**：按文件修改时间（mtime）升序导入，mtime 相同时按路径排序；
   导入后的结果必须与按同样先后顺序在线同步的结果一致
3. （Tester 提出的缺口，Lead 决定）目录里所有 .json（包括 meta/ 和 activity_hr_zones/）统一按 mtime 排序；
   mtime 相同时按完整相对路径 `<kind>/<key>.json` 排序。已知限制：mtime 的精度取决于文件系统，
   写入时间极近的两个文件可能顺序相同，此时按路径决定，不一定等于真实的抓取顺序
4. 公开接口补充：`Store.apply_raw(account_id, kind, key, payload) -> None`：保存一条原始数据并按上述规则更新结构化表

### 已知限制（2026-11-21，Codex 第 4 次审查提出，经用户决定接受）
- 同一条运动先被修正日期、移到另一个范围，随后又被删除时，**在线同步结果正确**，但 rebuild 可能把它恢复回来。
  原因是每个 (kind, key) 只保留最新一份原始数据，中间那次日期修正的历史被覆盖了
- 影响：只在 rebuild 时出现，并且需要"改日期后又删除"这种少见的操作；重新同步或补拉对应时间段即可纠正
- 后续改进：范围型原始数据保留完整历史版本，见 GitHub Issue「保留范围型原始数据的历史版本」

## 验收标准
- [ ] 解析：给定 fixture JSON，正确解析出上表所有字段；字段缺失时存 NULL，不报错
- [ ] 解析：HRV 的 status 有值但 lastNightAvg 为空时（实测出现过），当天 HRV 均值记为 NULL，status 照常保存
- [ ] 解析：全天心率中值为 null 的点（没戴表）跳过，不存 0
- [ ] 时区：睡眠和运动时间只取 `*GMT` 字段；fixture 中故意让 Local 字段偏差 16 小时，结果不受影响
- [ ] 幂等：同一天同步两次，各表行数不变，内容更新为最新值；心率点按时间戳去重
- [ ] 原始数据：每次拉取的原始 JSON 存进 raw_payload，并能单独从 raw_payload 重建所有结构化表
- [ ] 增量：`sync` 只请求"最后一天往前 2 天"到今天（Garmin 有时会补数据）
- [ ] 补拉：`backfill --days N` 可以中断后继续；单天失败时记录下来并继续下一天，最后汇总
- [ ] 运动心率区间：已经拉过的运动不重复请求
- [ ] 限流：请求之间至少间隔 1 秒；遇到 429 时指数退避重试，最多 3 次，仍失败就停止本次同步并写 sync_log
- [ ] 认证：token 失效且无法自动续期时，给出明确提示"请运行 garmin-recovery login"，退出码非 0
- [ ] 安全：日志和异常信息中不出现密码和 token；数据库和 token 路径都在 .gitignore 范围内
- [ ] 区域：每个账号按自己的 region 设置 `is_cn`；一个 cn 账号和一个 global 账号可以同时同步
- [ ] 多账号隔离：两个账号写入同一天的数据互不覆盖；存储层的每个查询函数都必须传 account_id
- [ ] 多账号容错：一个账号 token 失效，其他账号照常同步，status 里标出失效的账号
- [ ] 导入：`import-raw` 能导入 backfill_raw.py 保存的目录，结果与在线同步相同
- [ ] 饮食：营养接口返回空或报错时，daily_nutrition 不写入行，不影响其他数据
- [ ] 测试不访问网络：除 `ingest/garmin.py` 外，所有测试使用假 DataSource 和 fixture

## 涉及文件
- src/garmin_recovery/**（见上方模块）
- tests/fixtures/*.json（虚构数据，结构参考 tests/fixtures/structure/ 里的脱敏样例）
- tests/test_parse.py、tests/test_storage.py、tests/test_sync.py
- pyproject.toml（依赖：garminconnect==0.3.20、python-dotenv、typer）

## 开放问题
1. ~~确认中国区能拿到 HRV、睡眠、静息心率~~ **已解决（2026-11-20 探测）**：7 天里 HRV 6 天、
   静息心率 7 天、睡眠 6 天有数据，字段名与上表一致
2. ~~Instinct 3 在另一个账号~~ **已决定支持多账号（ADR-003）**。家人账号也是中国区
3. **数据来源设备**：每日数据里是否带设备 ID，等脱敏样例出来后确认；如果不带，只在运动记录上记录设备
4. **全天心率、运动区间的字段**：未经过探测脚本验证，实现时先补充到探测脚本里跑一次
5. 历史补拉天数：建议 365 天。每天约 4 个请求，加上运动区间请求，按 1 秒间隔估计需要 30–40 分钟
6. 定时同步：建议 systemd timer（每天 9:00 和 21:00），放在下一份部署规格里
7. 本机没有装 uv：开发前先安装，或者把 AGENTS.md 改成 pip/venv
