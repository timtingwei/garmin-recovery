"""weight-fix 页面的静态检查（docs/specs/weight-fix.md 第 1、4、5、6.2 节）。

项目没有 JS 测试框架，交互行为（点"改"出编辑框、删除确认弹窗、改删后刷新今日页和趋势页、
三种情况的显示 / 隐藏）由 Lead 冒烟。这里沿用 tests/test_deficit_streak_ui.py 的做法，只检查：
- 规格里写明的用户可见文案的固定片段（插值两边）、接口路径和字段名
- "某页面的代码" = 页面模块及其通过相对 import 引用的全部模块（共享卡片放进新模块也算）
- 不断言变量名、函数名、CSS 类名、DOM 结构
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from garmin_recovery.storage.db import Store
from garmin_recovery.web.app import create_app

STATIC = Path(__file__).resolve().parent.parent / "src" / "garmin_recovery" / "web" / "static"

_IMPORT_RES = [
    re.compile(r"""\b(?:import|export)\b[^;'"`]*?\bfrom\s*["'](\.{1,2}/[^"']+)["']"""),
    re.compile(r"""\bimport\s*\(\s*["'](\.{1,2}/[^"']+)["']\s*\)"""),
    re.compile(r"""\bimport\s*["'](\.{1,2}/[^"']+)["']"""),
]

TODAY = "pages/today.js"
FOOD = "pages/food.js"
TREND = "pages/trend.js"


def _read(path: Path) -> str:
    assert path.is_file(), f"{path} 不存在"
    return path.read_text(encoding="utf-8")


@cache
def closure(entry: str) -> tuple[Path, ...]:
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


def strip_js_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(^|[\s;{}(),])//[^\n]*", r"\1", text)


def src(entry: str) -> str:
    """页面模块及其引用模块的源码（去掉注释，注释里的文案不算）。"""
    return strip_js_comments("\n".join(_read(p) for p in closure(entry)))


@cache
def all_js() -> str:
    return strip_js_comments("\n".join(_read(p) for p in sorted(STATIC.rglob("*.js"))))


def missing(text: str, fragments: list[str]) -> list[str]:
    return [f for f in fragments if f not in text]


# ================================================================ 1 手动体重管理


def test_api_client_has_weight_endpoints() -> None:
    """规格 1：前端请求 GET /api/weight?days=、PATCH 和 DELETE /api/weight/{id}。"""
    code = all_js()
    assert re.search(r"""["'`]GET["'`][^\n]*/api/weight\?days=""", code), "GET /api/weight?days="
    assert re.search(r"""["'`]PATCH["'`][^\n]*/api/weight/""", code), "PATCH /api/weight/{id}"
    assert re.search(r"""["'`]DELETE["'`][^\n]*/api/weight/""", code), "DELETE /api/weight/{id}"


def test_food_recent_weights_card_copy() -> None:
    """规格 1：饮食页"最近称重"列表：日期时间、体重、来源标签（手动 / Garmin）、可疑标记。"""
    code = src(FOOD)
    assert missing(code, ["最近称重", "手动", "Garmin", "kg"]) == []
    for field in ("source", "suspect", "weight_kg", "ts_utc"):
        assert re.search(rf"\b{field}\b", code), field


def test_food_edit_delete_buttons_manual_only() -> None:
    """验收：手动条目有"改""删"按钮，Garmin 条目没有（按 source 或 id 是否为 null 区分）。"""
    code = src(FOOD)
    assert re.search(r"""[>"'`]\s*改\s*[<"'`]""", code), "应有「改」按钮"
    assert re.search(r"""[>"'`]\s*删\s*[<"'`]""", code), "应有「删」按钮"
    assert re.search(
        r"""["'`]manual["'`]|["'`]garmin["'`]|\.id\s*(?:!==?|===?)\s*null|\.id\s*\?|\.id\s*&&""",
        code,
    ), "按来源（manual / garmin）或 id 是否为 null 决定是否显示改删按钮"


def test_food_delete_requires_confirm() -> None:
    """验收：删除需要确认（"删除 12月9日 08:30 的 xx.x kg？"）。"""
    code = all_js()  # 点击处理可能在 app.js
    assert re.search(r"\bconfirm\s*\(", code), "删除前应弹出确认"
    assert missing(code, ["删除 ", " 的 ", "kg？"]) == []


def test_food_suspect_tip_copy() -> None:
    """规格 1：可疑条目提示"这次和趋势相差 x.x kg，是不是填错了？"。"""
    assert missing(src(FOOD), ["这次和趋势相差", "kg，是不是填错了？"]) == []


# ================================================================ 4 每周速度说明


def test_trend_weekly_rate_note() -> None:
    """规格 4：趋势页"每周速度"下注明"按 n 天内 m 次称重"。"""
    code = src(TREND)
    assert missing(code, ["每周速度", "天内", "次称重"]) == []
    assert re.search(r"\bspan_days\b", code)


# ================================================================ 5 预计达成补充


@pytest.mark.parametrize("page", [TODAY, TREND])
def test_progress_card_weight_eta_line(page: str) -> None:
    """规格 5：减重进度卡片主数字下方"按最近称重速度：约 n 天（前几周含较多水分，通常偏快）"；
    weight_eta_days 为 null 时不显示。"""
    code = src(page)
    assert missing(code, ["按最近称重速度：约", "天（前几周含较多水分，通常偏快）"]) == []
    assert re.search(r"\bweight_eta_days\b", code)


@pytest.mark.parametrize("page", [TODAY, TREND])
def test_progress_card_bmr_gap_tip(page: str) -> None:
    """验收：|bmr_gap_pct| ≥ 15 时显示检查资料提示，< 15 不显示。"""
    code = src(page)
    fragments = [
        "Garmin 估算的基础代谢和公式相差",
        "请检查 Garmin Connect 个人资料里的体重、身高是否正确",
    ]
    assert missing(code, fragments) == []
    assert re.search(r"\bbmr_gap_pct\b", code)
    assert re.search(r"Math\.abs\([^)]*bmr_gap_pct[^)]*\)\s*>=\s*15\b", code) or re.search(
        r"bmr_gap_pct[\s\S]{0,80}>=\s*15\b|bmr_gap_pct[\s\S]{0,80}<=\s*-15\b", code
    ), "阈值：|bmr_gap_pct| ≥ 15（等于 15 也显示）"


# ================================================================ 6.2 每日反馈


def test_today_daily_feedback_copy() -> None:
    """规格 6.2：今日页缺口卡片"按现在吃的，今天 ≈ 减脂 {fat_g_today} 克，让目标近了
    {eta_gain_days} 天"；只有 fat_g_today 时只显示前半句；都为 null 时不显示。"""
    code = src(TODAY)
    assert missing(code, ["按现在吃的，今天 ≈ 减脂", "克，让目标近了"]) == []
    for field in ("fat_g_today", "eta_gain_days"):
        assert re.search(rf"\b{field}\b", code), field


# ================================================================ 静态文件经 FastAPI 返回


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Store(":memory:")))


@pytest.mark.parametrize("page", [TODAY, FOOD, TREND, "app.js", "api.js"])
def test_page_modules_served(client: TestClient, page: str) -> None:
    for p in closure(page):
        rel = p.relative_to(STATIC.resolve()).as_posix()
        resp = client.get(f"/static/{rel}")
        assert resp.status_code == 200, rel
        assert resp.text == p.read_text(encoding="utf-8"), rel
