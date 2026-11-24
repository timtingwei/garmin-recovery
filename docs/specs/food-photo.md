# 规格：饮食页改版、常用组合、拍照识别（food-photo）

- 状态：已完成（2026-11-23，PR #34 #36）
- 来源：2026-11-22～23 用户与 Lead 讨论确定；设计稿：饮食页三屏（饮食页 / 拍照 / 识别结果）
- 依赖：nutrition-weight、deficit-health PR A（均已合并）；ADR-009
- 拆成两个 PR：**A** 饮食页改版 + 常用组合（不涉及 AI），**B** 拍照识别

## 目标
1. 降低记录成本：常吃的一餐一键记录；不常吃的拍照识别，确认后记录
2. 页面更简洁：手动输入表单默认收起
3. 拍照识别的结果是草稿，用户能快速纠正（份量、合餐比例、增删）

## 非目标
- 保存照片（用户决定：不保存）
- 识别营养素（蛋白质、脂肪、碳水），本期只要热量
- 条形码扫描、语音识别（iPhone 键盘自带的语音输入即可）
- 修改或重命名已保存的常用组合（只能新增、删除）

## 已决定的问题（2026-11-22～23 用户确认）
- 照片不保存；允许一次拍多张；合餐比例由用户自己选；没把握的项标"不确定，请确认"
- 手动输入表单收起到"+ 手动添加"按钮后面
- 模型：qwen3.8-flash（ADR-009）；功能做好后用户边用边验证

---

## PR A：饮食页改版 + 常用组合

### A1. 页面结构（从上到下）
1. 标题"饮食" + 日期选择（不变）
2. **今日缺口**卡片：与今日页一致（已吃 / 预计消耗 / 缺口 / 还差或已完成 / 吃回提示）
3. **操作区**：
   - 大按钮"拍照记录<餐别>"（PR B 才出现；没有配置 Key 时不出现）
   - 常用组合按钮（如"早餐 A · 955"），点一下把组合里的所有食物记到当前餐别
   - 现有的常用食物按钮（单个食物）也放在这里
   - "+ 手动添加"：点开后显示现在的手动输入表单（餐别、食物名、卡路里、份数、存为常用）
   - 当前餐别按时间自动选择，可点按切换（沿用现有逻辑）
4. **各餐记录**（不变，可点按修改、删除）+ "这天没记全"
5. **记录体重**（不变）

### A2. 常用组合
- 一个组合 = 名字 + 若干食物（每样：名字、卡路里）
- 新建方式：
  - 某一餐已经记录好后，在这一餐的标题旁点"存为组合"，默认名字"<餐别> <A/B/C…>"，可改名（1–20 个字）
  - （PR B）识别结果页勾选"存为常用组合"
- 点组合按钮：把每样食物各记一条到当前餐别（与手动记录的条目一样，之后可以单独修改、删除）
- 长按（或点组合后面的"×"）删除组合，删除前确认；删除组合不影响已记录的饮食
- 每个账号最多 30 个组合；按使用次数排序

### A3. 数据与接口
- 新表 `food_combo(id, account_id, name, items TEXT /* JSON [{name, kcal}] */, use_count, created_at)`
- `NutritionStore`：`combos(account_id)`、`add_combo(account_id, name, items) -> int`、`delete_combo(account_id, combo_id)`、
  `log_combo(account_id, combo_id, day, meal) -> list[int]`（每样食物一条 food_log，use_count + 1）
- API：
  - `GET /api/food/combos` → `[{id, name, items, kcal, use_count}]`（kcal = 各项合计）
  - `POST /api/food/combos` `{name, items: [{name, kcal}]}` → 201；name 1–20 字（去首尾空格），items 1–20 项，每项 name 1–80 字、kcal 0–5000；超过 30 个 → 409 `too_many_combos`
  - `POST /api/food/combos/{id}/log` `{day, meal}` → 201 `{log_ids}`；day 受现有"只能记录过去 7 天"限制
  - `DELETE /api/food/combos/{id}` → 204
  - 别人的组合一律 404
- `GET /api/food` 增加 `combos`（同上）

### PR A 规格缺口决议（2026-11-23，Tester 提出，Lead 决定）
1. `POST /api/food/combos` 返回 201 + 组合对象 `{id, name, items, kcal, use_count}`
2. 组合名保存去掉首尾空格后的值；食物名同样去空格，只有空格的视为空（422）；允许重名
3. `log_ids` 与 items 顺序一致；每条 servings = 1
4. `/log` 请求体不合法（未知餐别、日期格式错、缺字段）→ 422；超出 7 天 → 422 `day_out_of_range`；两种情况都不写任何记录、use_count 不变
5. 存储层不检查 7 天和字段范围（与现有约定一致），但会检查 30 个上限（抛 OverflowError）
6. use_count 相同时按 id 升序
7. kcal 接受小数
8. 别人的组合：请求体合法时先返回 404（不暴露是否存在之外的信息）；请求体本身不合法时 422 先于 404（由请求校验决定）

### PR A 验收标准
- [ ] 组合的新增、列出、记录、删除；记录后每样食物各一条 food_log，可单独修改删除
- [ ] 校验：名字、项数、卡路里范围；30 个上限 409
- [ ] 记录组合受 7 天限制；use_count 增加并影响排序
- [ ] 多账号隔离：看不到、记不了、删不了别人的组合
- [ ] 界面（Playwright 冒烟）：手动表单默认收起；"存为组合"→ 组合按钮出现 → 点按记录；删除组合

---

## PR B：拍照识别

### B1. 流程（设计稿 ② ③）
1. 饮食页点"拍照记录<餐别>"→ 进入拍照页：
   - "再拍一张"（`<input type=file accept=image/* capture=environment>`）、"从相册选"（可多选）
   - 最多 4 张；每张可删除；照片在手机上用 canvas 压缩到最长边 1024 px、JPEG 质量 0.85
   - "补充一句（可选）"输入框，提示文字"有没有被挡住的、放了油或酱的？例如：馒头只吃了一半"，最多 100 字
   - "识别 N 张照片"按钮
2. 识别中显示进度（通常 5–10 秒）；失败时提示"识别失败，可以手动添加"并保留照片和补充说明，可重试
3. 识别结果页（设计稿 ③）：
   - 每样食物一张卡片：名字、热量、份量描述
   - 份量"小 / 中 / 大"：中 = 识别的克数，小 = × 0.7，大 = × 1.3
   - 模型判断为"整盘 / 合餐"的菜多一行"我吃了 全部 / ½ / ⅓ / ¼"，默认"全部"
   - 置信度 low 的卡片黄框 + "不确定，请确认"
   - 名字里含坚果、油、酱类关键词的卡片显示提示"这类食物照片很难估，建议称重"
   - 可以改名字、直接改热量（改了热量后份量按钮不再生效）、删除某一样、"+ 漏了一样"（手动输入名字和热量）
   - 合计；"存为常用组合"勾选框（默认不勾，名字默认"<餐别> <A/B/C…>"）
   - "全部记录到<餐别>"：每样一条 food_log（kcal = 最终热量，servings = 1）
4. 照片和识别结果都不落库；离开页面即丢弃

### B2. 识别接口
- `GET /api/food/vision` → `{enabled: bool}`（服务器配置了 `DASHSCOPE_API_KEY` 才为 true）
- `POST /api/food/recognize`，JSON：`{images: [base64 JPEG 字符串，不带 data: 前缀], hint?: str, meal}`
  - 1–4 张，每张解码后 ≤ 1.5 MB 且是 JPEG/PNG；hint ≤ 100 字；否则 422 `invalid_image` / `too_many_images` / `invalid_hint`
  - 每个网页用户每天（账号时区）最多 40 次，超过 429 `rate_limited`
  - 未配置 → 503 `vision_unavailable`；模型调用失败或返回无法解析 → 502 `vision_failed`（不透传原始消息）
  - 成功 → `{items: [{name, portion, grams, kcal_per_100g, kcal, confidence, shared, hard_to_estimate}], total_kcal}`
    - `kcal` 由服务器按 grams × kcal_per_100g ÷ 100 重新计算（四舍五入到整数），不直接用模型给的 kcal
    - `confidence` 只能是 high/medium/low（其他值当 low）；`shared` 布尔；`hard_to_estimate` 由服务器按关键词判断
    - grams、kcal_per_100g 缺失或不合理（≤ 0、grams > 3000、kcal_per_100g > 950）的项丢弃
- 照片、hint、模型原始回复都不写日志（日志只记模型名、耗时、项数、异常类型）

### B3. 实现约定（测试依赖这些接口）
`garmin_recovery/vision/qwen.py`：
```python
@dataclass(frozen=True)
class FoodItem:
    name: str
    portion: str
    grams: float
    kcal_per_100g: float
    confidence: str      # high / medium / low
    shared: bool

class VisionError(Exception): ...   # 消息只写类型，不带原始回复

class FoodVision(Protocol):
    def recognize(self, images: list[bytes], hint: str | None) -> list[FoodItem]: ...

class QwenVision:   # 真实实现：urllib 调用 OpenAI 兼容接口
    def __init__(self, api_key: str, model: str = "qwen3.8-flash",
                 base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1", timeout: float = 60): ...

def parse_items(text: str) -> list[FoodItem]   # 解析模型回复（可能带 ```json 包裹），按 B2 规则清洗；无法解析抛 VisionError
HARD_KEYWORDS: tuple[str, ...]                 # 坚果、花生、杏仁、核桃、腰果、瓜子、油、酱、沙拉、芝麻、黄油、奶油
def hard_to_estimate(name: str) -> bool
```
- `create_app(..., food_vision: FoodVision | None = None)`；`run` 命令在有 `DASHSCOPE_API_KEY` 时传入 `QwenVision(key, os.getenv("FOOD_VISION_MODEL", "qwen3.8-flash"))`
- 识别调用在线程里执行（`asyncio.to_thread`）
- 提示词（prompt）写在 `vision/qwen.py`，要求只输出 JSON：`{"items":[{"name","portion","grams","kcal_per_100g","confidence","shared"}]}`，
  并说明：用筷子碗盘作参照、按《中国食物成分表》、整盘合餐的菜 shared = true、把用户的补充说明当作事实

### PR B 规格缺口决议（2026-11-23，Tester 提出，Lead 决定）
1. 0 张图片 → 422 `invalid_image`；超过 4 张 → 422 `too_many_images`
2. 1.5 MB = 1,500,000 字节（解码后）
3. 格式按文件头判断（JPEG `FF D8 FF`、PNG `89 50 4E 47 0D 0A 1A 0A`）
4. kcal 四舍五入（162.5 → 163），不用银行家舍入
5. total_kcal = 各项取整后 kcal 之和
6. 识别抛出任何异常（包括非 VisionError）→ 502 `vision_failed`，不透传原始消息
7. 判断顺序：503（未配置）→ 422（校验）→ 429（次数）→ 调用模型；422、503 不计次，调用模型后无论成败都计 1 次；计数在内存里，重启后清零
8. confidence 不区分大小写（"HIGH" → high）；缺 portion 当空字符串；`{}`、`{"items": "x"}` → VisionError
9. hint 去掉首尾空格，空的当 None
10. meal 只做校验（未知餐别 422），识别本身不使用；记录时用前端当前选择的餐别
11. 图片按文件头标注 data URL 类型（PNG → image/png，其余 image/jpeg）

### PR B 验收标准
- [ ] 测试中用假的 FoodVision（不访问网络）；`parse_items` 用固定文本测试清洗规则
- [ ] 未配置 503、enabled=false；图片数量 / 大小 / 格式 / hint 校验；每天 40 次上限 429（按账号时区换日）
- [ ] kcal 由服务器重算；不合理的项丢弃；confidence 规范化；hard_to_estimate 关键词
- [ ] 模型失败 502 且不透传原始消息；照片和 hint 不出现在日志和数据库中
- [ ] 识别不写任何数据；"全部记录"走现有的 food_log 接口（或 PR A 的组合接口）
- [ ] 多账号隔离：次数限制按网页用户分别计算
- [ ] 界面（Playwright 冒烟，用假识别结果）：拍多张、删除一张、补充一句、份量与合餐比例换算、改热量、增删项、存为组合、全部记录

## 部署
- NAS 的 YAML `environment` 增加 `DASHSCOPE_API_KEY`（和可选的 `FOOD_VISION_MODEL`）；部署文档说明 Key 的获取和费用预警
- 不配置时拍照按钮不出现，其他功能不受影响

## 开放问题
（无）
