"""deficit-streak PR B（界面与算法说明）的静态检查。

依据 docs/specs/deficit-streak.md 第 3、4 节（Issue #41）。

项目没有 JS 测试框架，交互行为（撒花、按钮重新出现、迟到的庆祝、切换月份、点格子明细、
徽章点亮）按规格「验收标准 → 界面（Playwright 冒烟）」由 Lead 冒烟，不在这里测。

这里只对静态文件做"不过度约束实现"的检查：
- 只断言规格里写明的用户可见文案片段、接口路径和字段名、删除项；
  不断言变量名、函数名、CSS 类名、DOM 结构或文件拆分方式
- "某页面的代码" = 该页面模块（pages/today.js 等）及其通过相对 import 引用的全部模块，
  所以文案放进新拆出的模块（例如共享的缺口卡片）也算数
- 点击、localStorage、迟到的庆祝等逻辑可能放在 app.js，所以连续达成相关检查用全部前端 JS
- 文案带插值的地方只检查插值两边的固定片段
- "删除项"检查会先去掉注释，注释里提到旧文案不算

规格缺口 / 假设（见汇报）：
- 安全下限提示只检查"已按安全下限"，不检查 1200/1500 数字（接口只有 floor_applied 标记）
- 月历汇总只检查规格里写明的"达标天数""最长连续""累计缺口"和 7700 换算；
  明细检查"✅ 达成""饮食没记全，不计入"，图例检查"只统计饮食记全的日子"
- 恢复分基线建立中：旧文案"需要至少 14 天的 HRV 数据"应被替换
- 算法说明页"运动消耗吃回比例"改为双向生效，旧的"（不会小于 0）"不应再出现
  （已被 deficit-unify 2 推翻：吃回只作用在多做的运动上，相关断言已删除）

被 deficit-unify / energy-simple 取代的部分（Issue #60 改写，
新检查见 tests/test_energy_simple_ui.py）：
- 3.2「今天吃完了」只记在本设备 → deficit-unify 3.3 改为服务器锁定
- 4 算法说明页的基础代谢（Mifflin、完整度）、今日可吃额度 / 今日缺口 / 吃回比例三节、
  「连续达成与月历」标题 → energy-simple 5 的五节
  （手表消耗、校正系数、缺口与额度、连续达成、预计达成）
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsstatic import strip_js_comments

from garmin_recovery.storage.db import Store
from garmin_recovery.web.app import create_app

STATIC = Path(__file__).resolve().parent.parent / "src" / "garmin_recovery" / "web" / "static"

_IMPORT_RES = [
    re.compile(r"""\b(?:import|export)\b[^;'"`]*?\bfrom\s*["'](\.{1,2}/[^"']+)["']"""),
    re.compile(r"""\bimport\s*\(\s*["'](\.{1,2}/[^"']+)["']\s*\)"""),
    re.compile(r"""\bimport\s*["'](\.{1,2}/[^"']+)["']"""),
]


# ================================================================ 辅助


def _read(path: Path) -> str:
    assert path.is_file(), f"{path.relative_to(STATIC)} 不存在"
    return path.read_text(encoding="utf-8")


@cache
def closure(entry: str) -> tuple[Path, ...]:
    """entry（相对 static/）及其通过相对 import 引用的全部模块。"""
    seen: list[Path] = []
    todo = [(STATIC / entry).resolve()]
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        text = _read(p)
        seen.append(p)
        for rx in _IMPORT_RES:
            for rel in rx.findall(text):
                todo.append((p.parent / rel).resolve())
    return tuple(seen)


def src(entry: str) -> str:
    """某页面模块及其引用模块的源码（拼接）。"""
    return "\n".join(_read(p) for p in closure(entry))


@cache
def all_js() -> str:
    """static/ 下全部前端 JS。"""
    return "\n".join(_read(p) for p in sorted(STATIC.rglob("*.js")))


def algorithms() -> str:
    return _read(STATIC / "algorithms.html")


def algorithms_no_comments() -> str:
    return re.sub(r"<!--.*?-->", "", algorithms(), flags=re.S)


def missing(text: str, fragments: list[str]) -> list[str]:
    return [f for f in fragments if f not in text]


TODAY = "pages/today.js"
FOOD = "pages/food.js"
TREND = "pages/trend.js"


# ================================================================ 3.1 删除项


@pytest.mark.parametrize("page", [TODAY, FOOD])
def test_old_remaining_deficit_tip_removed(page: str) -> None:
    """规格 3.1：删除原来的"还差 b：少吃 b kcal 或多走…"和饮食页的"缺口还差"。
    验收（界面）：今日缺口卡片不再出现"还差…少吃…"。"""
    code = strip_js_comments(src(page))
    assert "缺口还差" not in code
    assert "少吃" not in code, "旧提示「还差 b：少吃 b kcal…」应已删除"
    assert not re.search(r"还差[^\n`'\"]{0,40}少吃", code)


def test_remaining_deficit_no_longer_displayed() -> None:
    """规格 2.1：remaining_deficit 保留在接口里，但前端不再显示（任何前端 JS 都不再读取它）。"""
    assert "remaining_deficit" not in strip_js_comments(all_js())


# ================================================================ 3.1 今日缺口卡片


DEFICIT_CARD_FRAGMENTS = [
    "还可以吃",  # 大字：还可以吃 X kcal
    "超出",  # 或红色"超出 X kcal"
    "今天结束时预计缺口",  # 进度条
    "已吃",  # 明细
    "预计全天消耗",
    "今日可吃额度",
    "多走约",  # 超出：多走约 s 步（快走约 m 分钟）就能补回
    "快走约",
    "就能补回",
    "走不完也不要紧，缺口",  # 附"走不完也不要紧，缺口 a 依然在帮你减重"
    "依然在帮你减重",
    "已按安全下限",  # 安全下限触发
]


@pytest.mark.parametrize("page", [TODAY, FOOD])
def test_deficit_card_copy(page: str) -> None:
    """规格 3.1：今日缺口卡片（今日页）与饮食页顶部的大字、进度条、明细、步行建议、安全下限文案。"""
    assert missing(src(page), DEFICIT_CARD_FRAGMENTS) == []


def test_today_deficit_card_on_track_tips() -> None:
    """规格 3.1：还可以吃 ≥ 0 且预计缺口 ≥ D 时，今天显示
    "照现在的节奏，剩下的控制在 X kcal 以内就能达成"，看过去的日子显示"当天达成"。"""
    assert missing(src(TODAY), ["照现在的节奏，剩下的控制在", "以内就能达成", "当天达成"]) == []


@pytest.mark.parametrize("page", [TODAY, FOOD])
def test_deficit_card_uses_unified_fields(page: str) -> None:
    """规格 2.1 / 3.1：卡片基于 remaining_kcal（还可以吃/超出）、deficit_today（预计缺口）、
    suggested_kcal（今日可吃额度）、projected_burn（预计全天消耗）、
    steps_equiv / walk_minutes（步行建议）、floor_applied（安全下限）。"""
    code = src(page)
    fields = [
        "remaining_kcal",
        "deficit_today",
        "suggested_kcal",
        "projected_burn",
        "steps_equiv",
        "walk_minutes",
        "floor_applied",
    ]
    assert [f for f in fields if f not in code] == []


# ================================================================ 3.2 连续达成卡片


def test_streak_uses_api_fields() -> None:
    """规格 2.1 / 3.2：今日页使用 /api/today 的 energy.streak {current, yesterday_met, best}。"""
    code = all_js()
    assert "streak" in src(TODAY), "今日页应渲染连续达成卡片（读取 energy.streak）"
    for field in ("yesterday_met", "current", "best"):
        assert re.search(rf"\b{field}\b", code), field


def test_finish_today_button() -> None:
    """规格 3.2："今天吃完了"按钮。
    （原 test_finish_today_button_and_local_storage 还断言"点击后在 localStorage 记 {账号 id, 日期,
    已吃}"，已被 deficit-unify 3.3 取代：改为 POST /api/today/finish，
    见 test_energy_simple_ui.py。）"""
    assert "今天吃完了" in src(TODAY)


def test_badges_3_7_14_30() -> None:
    """规格 3.2：下一个徽章（3、7、14、30 天）的进度条；四个徽章，达到的点亮。"""
    assert re.search(r"\b3\s*,\s*7\s*,\s*14\s*,\s*30\b", all_js()), "应有 3、7、14、30 天四个徽章"


def test_best_streak_label() -> None:
    """规格 3.2："历史最长"显示 max(best, 显示的天数)。"""
    assert "历史最长" in all_js()


def test_encouragement_copy() -> None:
    """规格 3.2 鼓励文案（只检查插值两边的固定片段）：
    - 天数 0 且 best > 0："上次连续 {best} 天，已经证明你做得到。今天达成就重新开始"
    - 天数 0 且 best = 0："今天达成就是第 1 天"
    - today_met 且正好 3/7/14/30："连续 {n} 天达成！解锁新徽章"
    - today_met 其他："今天也做到了，再坚持 {差几天} 天解锁「{下一个} 天」徽章"
    - 其他："今天达成就是连续第 {current+1} 天，加油！"
    """
    fragments = [
        "上次连续",
        "天，已经证明你做得到。今天达成就重新开始",
        "今天达成就是第 1 天",
        "天达成！解锁新徽章",
        "今天也做到了，再坚持",
        "天解锁「",
        "天」徽章",
        "今天达成就是连续第",
        "天，加油！",
    ]
    assert missing(all_js(), fragments) == []


def test_not_met_today_copy() -> None:
    """规格 3.2：点了"今天吃完了"但预计缺口 < D 时显示"今天差 {D − 预计缺口}，明天继续"。"""
    assert missing(all_js(), ["今天差", "明天继续"]) == []


def test_late_celebration_copy() -> None:
    """规格 3.2 迟到的庆祝："昨天也达成了！连续 {current} 天 🔥"。"""
    assert "昨天也达成了！连续" in all_js()


# ================================================================ 3.3 缺口月历


def test_calendar_endpoint_requested() -> None:
    """规格 2.2 / 3.3：趋势页的月历请求 GET /api/deficit/calendar?month=YYYY-MM。"""
    code = all_js()
    assert "/api/deficit/calendar" in code
    assert "month" in code


def test_calendar_copy() -> None:
    """规格 3.3：汇总三格（达标天数 met_days / complete_days、本月最长连续、累计缺口约 kg =
    total_deficit_kcal ÷ 7700）、格子"没记全"、明细"缺口 a / 目标 D ✅ 达成"/"差 x"/
    "饮食没记全，不计入"、说明"只统计饮食记全的日子"。"""
    code = src(TREND)
    fragments = [
        "达标天数",
        "最长连续",
        "累计缺口",
        "没记全",
        "饮食没记全，不计入",
        "只统计饮食记全的日子",
    ]
    assert missing(code, fragments) == []
    assert re.search(r"✅\s*达成", code), "明细应有「✅ 达成」"
    assert "7700" in code, "累计缺口约 kg = total_deficit_kcal ÷ 7700"


def test_calendar_uses_api_fields() -> None:
    """规格 2.2 / 3.3：月历读取 days[].status / deficit 和 summary 的 met_days、complete_days、
    best_streak、total_deficit_kcal。"""
    code = src(TREND)
    fields = ["met_days", "complete_days", "best_streak", "total_deficit_kcal", "status", "deficit"]
    assert [f for f in fields if f not in code] == []


# ================================================================ 0.5 HRV 基线进度


def test_hrv_baseline_progress_copy() -> None:
    """规格 0.5：恢复分 baseline_building 时文案改为
    "个人基线建立中：已有 {hrv_nights} / 14 晚 HRV。睡觉时戴着手表，满 14 晚后显示恢复分"。
    验收（界面）：显示"已有 N / 14 晚 HRV"。"""
    code = src(TODAY)
    assert "hrv_nights" in code
    fragments = ["个人基线建立中：已有", "/ 14 晚 HRV", "睡觉时戴着手表，满 14 晚后显示恢复分"]
    assert missing(code, fragments) == []


def test_old_baseline_copy_replaced() -> None:
    """规格 0.5："界面文案改为…"——旧文案"需要至少 14 天的 HRV 数据"不再使用。"""
    assert "需要至少 14 天的 HRV 数据" not in strip_js_comments(all_js())


# ================================================================ 4 算法说明页


# test_algorithms_bmr_section、test_algorithms_budget_sections 已删除：
# energy-simple 5 去掉公式基础代谢
# （Mifflin）、完整度，额度 / 缺口 / 吃回合并为「缺口与额度」一节，不再有「非运动消耗」。
# 新检查见 test_energy_simple_ui.py 的 test_algorithms_five_sections /
# test_algorithms_section_content。


def test_algorithms_streak_section() -> None:
    """规格 4：「连续达成」一节：近似达标 70%、没记全的日子不计入。
    （原标题「连续达成与月历」按 energy-simple 5 改为「连续达成」，以标题开头匹配即可。）"""
    html = algorithms()
    assert missing(html, ["连续达成", "70%", "没记全"]) == []


def test_algorithms_old_formulas_removed() -> None:
    """规格 4 / 3.1：旧的"还差 = 目标缺口 − 今日缺口"、旧"建议摄入 = k × 平时消耗 …"公式不再出现。
    （原来还断言"不会小于 0"不出现（吃回双向生效），已被 deficit-unify 2 推翻：
    多做的运动 X⁺ = max(0, E − Ē) 本来就不会小于 0，该断言删除。）"""
    html = algorithms_no_comments()
    assert not re.search(r"还差\s*=\s*目标缺口", html)
    assert not re.search(r"建议摄入\s*=", html)


# ================================================================ 静态文件经 FastAPI 返回


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Store(":memory:")))


@pytest.mark.parametrize("page", [TODAY, FOOD, TREND, "app.js", "api.js"])
def test_page_modules_served(client: TestClient, page: str) -> None:
    """页面模块及其引用的全部模块（含新拆出的模块）都能经 /static/ 正常返回，内容与仓库文件一致。"""
    for p in closure(page):
        rel = p.relative_to(STATIC.resolve()).as_posix()
        resp = client.get(f"/static/{rel}")
        assert resp.status_code == 200, rel
        assert resp.text == p.read_text(encoding="utf-8"), rel


def test_algorithms_page_served(client: TestClient) -> None:
    """规格 4：/algorithms.html 返回更新后的页面（含"连续达成"；标题按 energy-simple 5 改写）。"""
    resp = client.get("/algorithms.html")
    assert resp.status_code == 200
    assert "连续达成" in resp.text
