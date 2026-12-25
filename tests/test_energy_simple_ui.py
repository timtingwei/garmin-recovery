"""界面 PR B（Issue #60）的静态检查。

依据：
- docs/specs/deficit-unify.md 3.3（今天的锁定读服务器）、3.4（月历 pending / locked）、
  4.2（ⓘ 计算过程弹层）、4.3（算法说明页）、4.4（被 energy-simple 取代为校正进度句）
- docs/specs/energy-simple.md 5（界面）、6（一次性「算法已更新」提示）、澄清 1–12

项目没有 JS 测试框架。点 ⓘ 打开 / 关闭弹层、弹层里代入的数值与主数字手算一致（差 ≤ 1）、
一次性提示第二次打开不再出现、点「今天吃完了」后刷新仍为已锁定等交互，由 Lead 冒烟。
这里沿用 tests/test_deficit_streak_ui.py、tests/test_weight_fix_ui.py 的做法，只检查：
- 规格里写明的用户可见文案片段（插值两边的固定片段）、接口路径、接口字段名、删除项
- 不断言变量名、函数名、CSS 类名、DOM 结构、文件拆分方式
- 文案检查前先去掉 JS 注释、HTML 标签，并解码 HTML 实体（≥ 写成 &ge; 也算）
- 弹层可能在页面模块里渲染，也可能在 app.js 的点击处理里渲染，所以弹层内容按全部前端 JS 检查；
  「某页面有 ⓘ 入口」按该页面模块及其相对 import 的模块检查
- 算式统一按「名称 = 公式」一行检查（规格 4.2：公式一行 + 代入一行 + 结果），减号允许 − 或 -
"""

from __future__ import annotations

import html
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

TODAY = "pages/today.js"
TREND = "pages/trend.js"
ME = "pages/me.js"

# ⓘ 可以直接写字符，也可以写成实体或 JS 转义
INFO = re.compile(r"ⓘ|&#9432;|&#x24d8;|\\u24d8|\\u\{24d8\}", re.I)
MINUS = r"\s*[−-]\s*"


# ================================================================ 辅助


def _read(path: Path) -> str:
    assert path.is_file(), f"{path} 不存在"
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


def text_of(code: str) -> str:
    """去掉 HTML 标签并解码实体，便于查用户可见文案（模板插值 ${…} 保留）。"""
    return html.unescape(re.sub(r"<[^<>]*>", "", code))


def src(entry: str) -> str:
    """页面模块及其引用模块的源码（去掉注释）。"""
    return "\n".join(strip_js_comments(_read(p)) for p in closure(entry))


@cache
def all_js() -> str:
    """static/ 下全部前端 JS（逐个文件去掉注释后拼接）。"""
    return "\n".join(strip_js_comments(_read(p)) for p in sorted(STATIC.rglob("*.js")))


@cache
def all_text() -> str:
    return text_of(all_js())


def missing(text: str, fragments: list[str]) -> list[str]:
    return [f for f in fragments if f not in text]


def has_field(code: str, field: str) -> bool:
    return re.search(rf"\b{re.escape(field)}\b", code) is not None


def algorithms_html() -> str:
    return re.sub(r"<!--.*?-->", "", _read(STATIC / "algorithms.html"), flags=re.S)


@cache
def sections() -> dict[str, tuple[str, str]]:
    """algorithms.html 的各节：{id: (h2 文字, 整节文字)}。"""
    out = {}
    for m in re.finditer(
        r"<section\b[^>]*\bid\s*=\s*[\"']([^\"']+)[\"'][^>]*>(.*?)</section>",
        algorithms_html(),
        flags=re.S,
    ):
        sid, body = m.group(1), m.group(2)
        h2 = re.search(r"<h2\b[^>]*>(.*?)</h2>", body, flags=re.S)
        out[sid] = (text_of(h2.group(1)).strip() if h2 else "", text_of(body))
    return out


# energy-simple 5：算法说明页的五节
FIVE = ["手表消耗", "校正系数", "缺口与额度", "连续达成", "预计达成"]


def section_by_title(title: str) -> tuple[str, str]:
    """按 h2 找一节（h2 以该标题开头，例如「连续达成与月历」也算「连续达成」）。
    返回 (id, 整节文字)。"""
    hits = [(sid, body) for sid, (h2, body) in sections().items() if h2.startswith(title)]
    assert hits, f"algorithms.html 没有标题为「{title}」的一节（<section id=…><h2>{title}…）"
    assert len(hits) == 1, f"标题为「{title}」的节不止一个：{[h for h, _ in hits]}"
    return hits[0]


# ============================================================ deficit-unify 3.3 锁定读服务器


def test_api_client_has_finish_endpoints() -> None:
    """3.1 / 3.3：前端请求 POST /api/today/finish（今天吃完了）和
    DELETE /api/today/finish（撤销）。"""
    code = all_js()
    assert re.search(r"""["'`]POST["'`][^\n]*/api/today/finish""", code), "POST /api/today/finish"
    assert re.search(r"""["'`]DELETE["'`][^\n]*/api/today/finish""", code), (
        "DELETE /api/today/finish"
    )


def test_finish_request_has_no_date() -> None:
    """3.1「只能锁今天：请求里不带日期」：finish 请求路径后面不带 ?date= 等参数。"""
    code = all_js()
    assert not re.search(r"/api/today/finish\?", code)
    assert not re.search(r"/api/today/finish\s*[\"'`]\s*\+", code), "路径后不要再拼参数"


def test_today_reads_server_finish() -> None:
    """3.3：今日页「今天是否达成」读 energy.finish = {met, …} | null。"""
    code = all_js()
    assert re.search(
        r"\bfinish\s*\??\.\s*met\b|\{[^}]*\bmet\b[^}]*\}\s*=\s*[^;\n]*\bfinish\b", code
    ), "应读取 energy.finish.met"
    assert "今天吃完了" in text_of(src(TODAY))


def test_today_has_undo_button() -> None:
    """3.1：DELETE 对应「撤销」按钮。"""
    assert "撤销" in all_text()


def _gr_done_problems(code: str) -> list[str]:
    lits = list(re.finditer(r"""(["'`])gr\.done\1""", code))
    if not lits:
        return ["找不到 gr.done：3.3 要求读到旧值直接删除（localStorage.removeItem）"]
    problems = []
    for m in lits:
        before = code[max(0, m.start() - 40) : m.start()]
        if re.search(r"removeItem\s*\(\s*$", before):
            continue
        decl = re.search(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*$", before)
        if not decl:
            problems.append(f"gr.done 只能用于删除：{code[m.start() - 40 : m.end() + 20]!r}")
            continue
        name = decl.group(1)
        for use in re.finditer(rf"(?<![\w$.]){re.escape(name)}(?![\w$])", code):
            ctx = code[max(0, use.start() - 30) : use.start()]
            if re.search(r"\b(?:const|let|var)\s+$", ctx):
                continue  # 声明本身
            if re.search(r"removeItem\s*\(\s*$", ctx):
                continue
            problems.append(
                f"{name}（= gr.done）只能用于 removeItem："
                f"{code[use.start() - 30 : use.end() + 20]!r}"
            )
    return problems


def test_local_gr_done_no_longer_used() -> None:
    """3.3 / 验收「旧的 gr.done localStorage 值被忽略并删除」：前端代码里 gr.done 只出现在
    localStorage.removeItem 里（或者赋给一个常量、该常量只用于 removeItem），不再读取或写入。"""
    assert _gr_done_problems(all_js()) == []


# ============================================================ deficit-unify 3.2 / 3.4 待确认、锁定


@pytest.mark.parametrize("page", [TODAY, TREND])
def test_pending_status_shown(page: str) -> None:
    """3.2 / 3.4：数据没同步完的昨天、前天显示「待确认」
    （今日页本周圆点 / 连续达成，趋势页月历）。"""
    code = src(page)
    assert re.search(r"""["'`]pending["'`]""", code), "应处理 status / yesterday_status = pending"
    assert "待确认" in text_of(code)


def test_calendar_locked_day_shows_actual_deficit() -> None:
    """3.4：月历每天的 locked；锁定为达成的日子即使实际缺口 < D 也显示达成，
    详情里另外显示实际缺口。"""
    code = src(TREND)
    assert has_field(code, "locked")
    assert "实际缺口" in text_of(code)


# ================================================================ deficit-unify 4.2 ⓘ 入口


@pytest.mark.parametrize("page", [TODAY, TREND, ME])
def test_info_buttons_present(page: str) -> None:
    """4.2 / energy-simple 5：今日页（还要多少天、缺口、全天消耗、可吃额度、还可以吃）、
    趋势页（预计达成、月历详情、平均缺口、理论减重）、我的（手表校正）都有 ⓘ。"""
    assert INFO.search(src(page)), f"{page} 没有 ⓘ"


# ================================================================ 4.2 今日 / 当天缺口卡片的弹层


def test_burn_popover_breakdown_fields() -> None:
    """4.2 / energy-simple 4.2 burn_breakdown：
    今天 {bmr(=b_ref), fraction, active_so_far, rest_fill,
    exercise, c, total}；过去 {garmin_active, garmin_bmr, c, total}。全天消耗 ⓘ 按这些字段拆分。"""
    code = all_js()
    fields = ["burn_breakdown", "active_so_far", "rest_fill", "garmin_active", "garmin_bmr"]
    assert [f for f in fields if not has_field(code, f)] == []


def test_burn_popover_formula() -> None:
    """4.2 / energy-simple 5：全天消耗 ⓘ 有「全天消耗 = …」一行，列出基础代谢、运动，
    最后一行是「× 校正 c（一句话）」。"""
    t = all_text()
    assert re.search(r"全天消耗\s*=", t), "缺「全天消耗 = …」公式行"
    assert missing(t, ["基础代谢", "运动"]) == []
    assert re.search(r"×\s*校正", t), "最后一行应是「× 校正 c」"


def test_burn_popover_correction_sentence() -> None:
    """energy-simple 5：全天消耗 ⓘ 最后一行带校正的一句话（correction.sentence）；
    c 未启用时 sentence 就是进度句（后端给出）。"""
    code = all_js()
    assert has_field(code, "correction")
    assert has_field(code, "sentence")


def test_deficit_popover_formula() -> None:
    """4.2：缺口 = 全天消耗 − 已吃（今天为预计全天消耗）。"""
    assert re.search(rf"缺口\s*=\s*(?:预计)?全天消耗{MINUS}已吃", all_text())


def test_budget_popover_formula() -> None:
    """4.2 / 2：可吃额度 = 全天消耗 − D − (1 − r) × c × X⁺；触发安全下限时写明。
    只检查「额度 = 全天消耗 − 目标缺口（或 D）…」的开头、多做运动的字段和安全下限说明。"""
    t = all_text()
    assert re.search(rf"额度\s*=\s*(?:预计)?全天消耗{MINUS}(?:目标缺口|目标|D)", t)
    code = all_js()
    assert has_field(code, "extra_exercise_kcal") or has_field(code, "eat_back_kcal")
    assert has_field(code, "budget_raw_kcal"), "触发下限时要写出原始额度 Q₀（budget_raw_kcal）"
    assert "安全下限" in t


def test_remaining_popover_formula() -> None:
    """4.2：还可以吃 = 额度 − 已吃。"""
    assert re.search(rf"还可以吃\s*=\s*(?:今日|当天)?(?:可吃)?额度{MINUS}已吃", all_text())


def test_eat_back_no_longer_negative() -> None:
    """deficit-unify 2：吃回只作用在比平时多的运动上（eat_back_kcal ≥ 0）；
    运动比平时少时额度按实际消耗算，不再显示「额度少 …」。"""
    assert not re.search(r"额度少", all_text())


# ================================================================ 4.2 / energy-simple 5 还要多少天


def test_eta_popover_fields() -> None:
    """energy-simple 4.2 explain：mode、trend_kg、target_kg、remaining_kg、rate_kg_per_week /
    plan_rate_kg、weigh_ins[{day, kg, used, suspect}]。"""
    code = all_js()
    fields = ["explain", "weigh_ins", "suspect", "rate_kg_per_week", "plan_rate_kg", "remaining_kg"]
    assert [f for f in fields if not has_field(code, f)] == []


def test_eta_popover_steps() -> None:
    """energy-simple 5「还要多少天 ⓘ」：
    1. 剩余：趋势体重 − 目标 = R kg
    2. 速度：最近 4 周 n 次称重的回归 = v kg/周
    3. 天数：R ÷ (−v ÷ 7) = 天数"""
    t = all_text()
    assert re.search(rf"趋势体重{MINUS}目标", t), "步骤 1：趋势体重 − 目标"
    assert "最近 4 周" in t and "次称重" in t, "步骤 2：最近 4 周 n 次称重"
    assert re.search(r"kg\s*/\s*周", t), "步骤 2：v kg/周"
    assert re.search(r"÷\s*\(?\s*[−-]?\s*[^\n]{0,20}÷\s*7\b", t), "步骤 3：R ÷ (−v ÷ 7)"


def test_eta_popover_suspect_weigh_in_note() -> None:
    """energy-simple 5 / 开放问题 3：被排除的称重灰显，
    并注明「和前一天趋势相差 ≥ 2 kg，已排除」。"""
    assert "和前一天趋势相差 ≥ 2 kg，已排除" in all_text()


def test_eta_plan_mode_copy() -> None:
    """energy-simple 2.2：计划模式「按计划每周 X kg；称满 2 周、至少 4 次后改按实际」。"""
    t = all_text()
    assert missing(t, ["按计划每周", "kg；称满 2 周、至少 4 次后改按实际"]) == []
    assert re.search(r"""["'`]plan["'`]""", all_js())


def test_eta_early_note_copy() -> None:
    """energy-simple 2.1：note = early 时显示「前几周含较多水分，通常偏快」。"""
    assert "前几周含较多水分，通常偏快" in all_text()
    code = all_js()
    assert re.search(r"""["'`]early["'`]""", code)
    assert has_field(code, "note")


def test_eta_not_losing_copy() -> None:
    """energy-simple 2.1：not_losing → 「最近 4 周体重没有下降」。"""
    assert "最近 4 周体重没有下降" in all_text()


@pytest.mark.parametrize("page", [TODAY, TREND])
def test_eta_old_reason_removed(page: str) -> None:
    """energy-simple 2 / 4.2：预计达成不再有 insufficient_days（complete_days 已删除），
    旧文案「记录满 7 天后显示预计时间」不再出现。"""
    code = src(page)
    assert "insufficient_days" not in code
    assert "记录满 7 天" not in text_of(code)


# ================================================================ 4.2 趋势页、月历


def test_trend_kcal_popovers() -> None:
    """4.2：热量趋势页「平均缺口」「理论减重」旁加 ⓘ；理论减重 = Σ缺口 ÷ 7700，
    平均缺口列出计入的日子。"""
    t = all_text()
    assert re.search(r"平均缺口\s*=", t), "缺「平均缺口 = …」公式行"
    assert re.search(r"理论减重\s*=\s*Σ?\s*缺口[^\n=]{0,20}÷\s*7700", t), "理论减重 = Σ缺口 ÷ 7700"


def test_calendar_detail_popover() -> None:
    """4.2：月历点选某天的详情加 ⓘ，算式同样是「缺口 = 全天消耗 − 已吃」（与当天卡片同一口径）。"""
    assert INFO.search(src(TREND))
    assert re.search(rf"缺口\s*=\s*(?:预计)?全天消耗{MINUS}已吃", all_text())


def test_trend_copy_follows_new_burn() -> None:
    """energy-simple 0 / 3：消耗改用手表原值；趋势页图例不再写「公式基础代谢」，
    预计达成标题不再写「加权平均缺口」。"""
    t = all_text()
    assert "公式基础代谢" not in t
    assert "加权平均" not in t


# ================================================================ energy-simple 5 我的 → 手表校正


def test_me_correction_row() -> None:
    """energy-simple 5：「我的 → 减重目标」下面加一行「手表校正」：一句话 + ⓘ。"""
    code = src(ME)
    t = text_of(code)
    assert "手表校正" in t
    assert t.index("手表校正") > t.index("减重目标"), "「手表校正」在「减重目标」下面"
    assert INFO.search(code)


def test_me_correction_popover_formula() -> None:
    """energy-simple 5 / 1.3：手表校正 ⓘ 写出四行算式和代入的数：
    平均摄入 Ī、体重速度 b、实际消耗 T = Ī − b × 7700、c = T ÷ W̄（手表平均消耗，限 0.70–1.30）。"""
    t = all_text()
    assert missing(t, ["平均摄入", "体重速度", "实际消耗", "手表平均消耗"]) == []
    assert re.search(rf"实际消耗\s*=\s*平均摄入{MINUS}体重速度\s*×\s*7700", t)
    assert re.search(r"实际消耗\s*÷\s*手表平均消耗", t)
    code = all_js()
    fields = ["avg_intake", "implied_burn", "avg_watch", "raw_ratio", "sentence"]
    assert [f for f in fields if not has_field(code, f)] == []


# ================================================================ 4.3 弹层链接到算法说明页


def _anchors(code: str) -> set[str]:
    return set(re.findall(r"algorithms\.html#([\w-]+)", code))


def test_popover_links_point_to_existing_sections() -> None:
    """4.3：各个 ⓘ 弹层底部链接到算法说明页对应一节；链接的锚点都存在。"""
    links = _anchors(all_js())
    assert links, "弹层里应有 /algorithms.html#… 链接"
    assert sorted(links - set(sections())) == []


def test_popover_links_cover_sections() -> None:
    """4.3：全天消耗 → 手表消耗、缺口/额度 → 缺口与额度、还要多少天 → 预计达成、
    手表校正 → 校正系数，这四节都被弹层链接到。"""
    titles = {sections()[a][0] for a in _anchors(all_js()) if a in sections()}
    need = ["手表消耗", "校正系数", "缺口与额度", "预计达成"]
    assert [n for n in need if not any(t.startswith(n) for t in titles)] == []


# ================================================================ 4.3 / energy-simple 5 算法说明页


@pytest.mark.parametrize("title", FIVE)
def test_algorithms_five_sections(title: str) -> None:
    """energy-simple 5：五节「手表消耗」「校正系数」「缺口与额度」「连续达成」「预计达成」，
    每节都是公式 + 一个代入虚构数字的例子。"""
    sid, body = section_by_title(title)
    assert "=" in body, f"{title}：缺公式"
    assert "例" in body, f"{title}：缺例子"


@pytest.mark.parametrize("title", FIVE)
def test_algorithms_toc_links_sections(title: str) -> None:
    """算法说明页目录里有这五节的链接（锚点 = 该节 id）。"""
    sid, _ = section_by_title(title)
    nav = re.search(r"<nav\b.*?</nav>", algorithms_html(), flags=re.S)
    assert nav, "缺目录"
    assert re.search(rf"href\s*=\s*[\"']#{re.escape(sid)}[\"']", nav.group(0)), sid


SECTION_FRAGMENTS = {
    "手表消耗": ["Garmin", "活动", "基础代谢", "今天"],
    "校正系数": ["周一", "7700", "30%", "14", "4 次"],
    "缺口与额度": ["已吃", "吃回", "安全下限"],
    "连续达成": ["今天吃完了", "待确认", "70%", "没记全"],
    "预计达成": ["趋势体重", "按计划", "2 kg", "前几周含较多水分"],
}


@pytest.mark.parametrize("title", FIVE)
def test_algorithms_section_content(title: str) -> None:
    """每节按规格写明的要点：
    - 手表消耗（0.1、0.3）：Garmin 活动 + Garmin 基础代谢；今天按平时补全
    - 校正系数（1.1–1.3）：每周一更新、× 7700、±30% 上限、记全 ≥ 14 天、称重 ≥ 4 次
    - 缺口与额度（deficit-unify 1.2、2）：缺口 = 全天消耗 − 已吃；只吃回多做的运动；安全下限
    - 连续达成（deficit-unify 3）：点「今天吃完了」锁定、待确认、接近 70%、没记全不计入
    - 预计达成（2）：趋势体重、计划模式、可疑称重（2 kg）排除、early 提示"""
    _, body = section_by_title(title)
    assert missing(body, SECTION_FRAGMENTS[title]) == []


def test_algorithms_old_concepts_removed() -> None:
    """energy-simple 5：去掉公式基础代谢、完整度、加权平均、连续记全；旧的能量相关各节
    （基础代谢、今日可吃额度、今日缺口、运动消耗吃回比例、校准系数 k）不再单独成节。"""
    t = text_of(algorithms_html())
    banned = ["Mifflin", "完整度", "加权平均", "连续记全", "校准系数", "公式基础代谢"]
    assert [b for b in banned if b in t] == []
    h2s = [h for h, _ in sections().values()]
    old = ["基础代谢", "今日可吃额度", "今日缺口", "运动消耗吃回比例", "校准系数"]
    assert [h for h in h2s if any(h.startswith(o) for o in old)] == []


def test_algorithms_other_sections_kept() -> None:
    """非能量的各节（恢复、负荷、睡眠需求、健康习惯分、训练负荷比）保留。"""
    t = text_of(algorithms_html())
    assert missing(t, ["恢复", "负荷", "睡眠需求", "健康习惯分", "训练负荷比"]) == []


# ================================================================ energy-simple 6 一次性提示

NOTICE = "算法已更新：消耗改用手表数据并按你的体重校正，过去的达成已按新算法重新计算"


def test_algorithm_update_notice_copy() -> None:
    """energy-simple 6：上线后第一次打开今日页提示一次（文案原样）。"""
    assert NOTICE in all_text()


def test_algorithm_update_notice_once_per_device() -> None:
    """energy-simple 6「只提示一次，记在本设备」：文案只在一个模块里出现；
    该模块（或它引用的模块）读写 localStorage；该模块是今日页的代码或 app.js。"""
    hits = [
        p
        for p in sorted(STATIC.rglob("*.js"))
        if NOTICE in text_of(strip_js_comments(p.read_text(encoding="utf-8")))
    ]
    assert len(hits) == 1, [p.relative_to(STATIC).as_posix() for p in hits]
    rel = hits[0].relative_to(STATIC).as_posix()
    assert hits[0].resolve() in closure(TODAY) or rel == "app.js", rel
    code = src(rel)
    assert re.search(r"localStorage\s*\.\s*getItem|localStorage\s*\[", code)
    assert re.search(r"localStorage\s*\.\s*setItem|localStorage\s*\[[^\]]+\]\s*=", code)


# ================================================================ 前端不再读已删除字段


@pytest.mark.parametrize(
    "field",
    [
        "weight_eta_days",  # energy-simple 3：并入主天数
        "weight_rate_kg",  # energy-simple 4.2 删除
        "bmr_gap_pct",  # energy-simple 3：口径差异提示删除
        # deficit-unify：PR B 删除 EnergyDay.deficit_kcal（total_deficit_kcal 不受影响）
        "deficit_kcal",
        "by_weight",  # energy-simple 3
        "half_life_days",  # energy-simple 3：加权平均删除
        "kcal_needed",  # energy-simple 4.2：旧 explain 字段
        "longest_run",  # energy-simple 3：连续记全删除
    ],
)
def test_removed_fields_not_read(field: str) -> None:
    """energy-simple 3 / 4.2、deficit-unify PR B：任何前端 JS 都不再读这些字段。"""
    assert not has_field(all_js(), field)


@pytest.mark.parametrize("field", ["avg_deficit", "complete_days"])
def test_removed_progress_fields_not_read_on_today(field: str) -> None:
    """energy-simple 4.2：weight_progress 删除 avg_deficit、complete_days。今日页代码不再读它们。
    （趋势页的 kcal_trend.summary.avg_deficit、月历 summary.complete_days 仍存在，不在此列。）"""
    assert not has_field(src(TODAY), field)


@pytest.mark.parametrize(
    "fragment",
    [
        "按最近称重速度：约",
        "Garmin 估算的基础代谢和公式相差",
        "请检查 Garmin Connect 个人资料里的体重、身高是否正确",
    ],
)
def test_removed_copy(fragment: str) -> None:
    """energy-simple 3：按称重速度的参照行（并入主天数）、基础代谢口径差异提示删除。"""
    assert fragment not in all_text()


# ================================================================ 静态文件经 FastAPI 返回


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Store(":memory:")))


@pytest.mark.parametrize("page", [TODAY, TREND, ME, "app.js", "api.js"])
def test_page_modules_served(client: TestClient, page: str) -> None:
    for p in closure(page):
        rel = p.relative_to(STATIC.resolve()).as_posix()
        resp = client.get(f"/static/{rel}")
        assert resp.status_code == 200, rel
        assert resp.text == p.read_text(encoding="utf-8"), rel


def test_algorithms_page_served(client: TestClient) -> None:
    """/algorithms.html 返回重写后的页面（含五节标题）。"""
    resp = client.get("/algorithms.html")
    assert resp.status_code == 200
    assert missing(text_of(resp.text), FIVE) == []


# ======================================================= Codex PR 65：吃完了 / 撤销后饮食页缓存失效


def _match_brace(code: str, i: int) -> int:
    """code[i] == "{"，返回配对的 "}" 的位置（跳过字符串和模板字符串里的括号）。"""
    depth, n = 0, len(code)
    while i < n:
        ch = code[i]
        if ch in "'\"`":
            q, i = ch, i + 1
            while i < n and code[i] != q:
                if code[i] == "\\":
                    i += 1
                elif q == "`" and code.startswith("${", i):
                    i = _match_brace(code, i + 1)
                i += 1
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise AssertionError("app.js 括号不配对")


_FUNC_HEADS = [
    re.compile(r"\b(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{"),
    re.compile(
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?"
        r"(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>\s*\{"
    ),
]
_FOOD_CACHE_CLEARED = re.compile(
    r"\bdelete\s+state\.food\.cache\s*\["
    r"|\bstate\.food\.cache\s*=(?!=)"
    r"|\bstate\.food\.cache\s*\[[^\]]+\]\s*=(?!=)\s*(?:null|undefined|void\s+0)\b"
)


def _function_bodies(code: str) -> dict[str, str]:
    out = {}
    for rx in _FUNC_HEADS:
        for m in rx.finditer(code):
            start = m.end() - 1
            out[m.group(1)] = code[start : _match_brace(code, start) + 1]
    return out


def _clears_food_cache(name: str, bodies: dict[str, str]) -> bool:
    """函数体里直接让 state.food.cache（或其中一天）失效，或直接调用了一个自身这样做的具名函数
    （如 clearFoodCaches）。只看一层：不顺着 render / 错误处理等间接调用找，否则出错路径里的
    清缓存也会被算上。"""
    body = bodies[name]
    if _FOOD_CACHE_CLEARED.search(body):
        return True
    return any(
        _FOOD_CACHE_CLEARED.search(ob)
        for other, ob in bodies.items()
        if other != name and re.search(rf"(?<![\w$.]){re.escape(other)}\s*\(", body)
    )


@pytest.mark.parametrize("call", ["finishToday", "unfinishToday"])
def test_finish_invalidates_food_cache(call: str) -> None:
    """Codex PR 65：饮食页和今日页共用缺口卡片（含 energy.finish）。app.js 里调用
    api.finishToday / api.unfinishToday 的每个具名函数，都要让饮食页缓存 state.food.cache 失效
    （delete 当天、整个清空，或直接调用一个这样做的函数），否则回到饮食页仍显示旧的锁定状态。"""
    code = strip_js_comments(_read(STATIC / "app.js"))
    bodies = _function_bodies(code)
    callers = [
        name
        for name, body in bodies.items()
        if re.search(rf"\bapi\s*\.\s*{call}\s*\(", body)
        and not any(  # 只看最内层：外层函数包含内层函数体时跳过外层
            o != name and re.search(rf"\bapi\s*\.\s*{call}\s*\(", ob) and ob in body
            for o, ob in bodies.items()
        )
    ]
    assert callers, f"app.js 里找不到调用 api.{call}() 的具名函数"
    assert [n for n in callers if not _clears_food_cache(n, bodies)] == []


def _blocks(code: str) -> list[tuple[int, int]]:
    """代码里每一对 { … } 的位置（跳过字符串；模板字符串里的 ${…} 也算一对）。"""
    out, stack, i, n = [], [], 0, len(code)
    while i < n:
        ch = code[i]
        if ch in "'\"":
            j = i + 1
            while j < n and code[j] != ch and code[j] != "\n":
                j += 2 if code[j] == "\\" else 1
            i = j + 1
            continue
        if ch == "`":
            i += 1
            while i < n and code[i] != "`":
                if code[i] == "\\":
                    i += 2
                elif code.startswith("${", i):
                    end = _match_brace(code, i + 1)
                    out.extend((s + i + 1, e + i + 1) for s, e in _blocks(code[i + 1 : end + 1]))
                    i = end + 1
                else:
                    i += 1
            i += 1
            continue
        if ch == "{":
            stack.append(i)
        elif ch == "}" and stack:
            out.append((stack.pop(), i))
        i += 1
    return out


def _today_base_day_problems(code: str) -> list[str]:
    blocks = _blocks(code)
    problems, found = [], 0
    for m in re.finditer(r"\bstate\.baseDay\s*=(?!=)", code):
        inner = min(
            (b for b in blocks if b[0] < m.start() < b[1]), key=lambda b: b[1] - b[0], default=None
        )
        if inner is None:
            continue
        block = code[inner[0] : inner[1] + 1]
        if not re.search(r"\bapi\s*\.\s*today\s*\(", block):
            continue  # 不是用 api.today() 的结果设定 baseDay
        found += 1
        if not re.search(r"\bstate\.todayDay\s*=(?!=)", block):
            line = code.count("\n", 0, m.start()) + 1
            problems.append(
                f"app.js 约第 {line} 行：用 api.today() 设了 state.baseDay，没有设 state.todayDay"
            )
    if not found:
        problems.append("app.js 里找不到用 api.today() 结果设定 state.baseDay 的代码")
    return problems


def test_base_day_from_today_also_sets_today_day() -> None:
    """Codex PR 65：先打开「我的」或饮食页再进今日页时，那里用 api.today() 设了 state.baseDay，
    却没设 state.todayDay，今日页把数据存进 todayCache[null]，锁定后切昨日 → 今天锁定就不见了。
    app.js 里每处用 api.today() 的结果设定 state.baseDay 的代码块（同一个 { } 内）都要给
    state.todayDay 赋值（例如 todayDay 未设时设为今天）。"""
    code = strip_js_comments(_read(STATIC / "app.js"))
    assert _today_base_day_problems(code) == []


# 重新加载当前页：go(state.page) 或 load()。只写 go("food") 不算（缺口月历等其他页不会重新加载）
_RELOAD_CURRENT = re.compile(r"\bgo\s*\(\s*state\.page\s*[,)]|(?<![\w$.])load\s*\(")
_CACHE_CLEARED = re.compile(
    _FOOD_CACHE_CLEARED.pattern + r"|\bstate\.calCache\s*=(?!=)|\bdelete\s+state\.calCache\s*\["
)


def _finish_reload_problems(code: str, call: str) -> list[str]:
    bodies = _function_bodies(code)
    callers = [n for n, b in bodies.items() if re.search(rf"\bapi\s*\.\s*{call}\s*\(", b)]
    callers = [
        n
        for n in callers
        if not any(o != n and o in callers and bodies[o] in bodies[n] for o in callers)
    ]
    if not callers:
        return [f"app.js 里找不到调用 api.{call}() 的具名函数"]
    problems = []
    for name in callers:
        body = bodies[name]
        clears = list(_CACHE_CLEARED.finditer(body))
        if not clears:
            problems.append(f"{name} 没有清掉 state.food.cache / state.calCache")
            continue
        rest = body[clears[-1].end() :]  # 最后一处清缓存之后
        rest = re.split(r"\bcatch\b", rest, maxsplit=1)[0]  # 出错处理不算
        ok = _RELOAD_CURRENT.search(rest) is not None or any(
            _RELOAD_CURRENT.search(ob)
            for other, ob in bodies.items()
            if other != name and re.search(rf"(?<![\w$.]){re.escape(other)}\s*\(", rest)
        )
        if not ok:
            problems.append(
                f"{name} 清掉缓存后，不在今日页时没有重新加载当前页"
                '（go(state.page) / load()；只调 render() 或只对饮食页 go("food") 不够）'
            )
    return problems


@pytest.mark.parametrize("call", ["finishToday", "unfinishToday"])
def test_finish_reloads_current_page(call: str) -> None:
    """Codex PR 65：点「今天吃完了」/「撤销」后请求还没返回就切到别的页
    （饮食页、趋势页的缺口月历…），返回时清掉了 state.food.cache / state.calCache，
    只调 render() 的话那一页会卡在「加载中…」。
    调用 api.finishToday / api.unfinishToday 的函数在清缓存之后（出错处理之外），直接或经一层
    具名函数调用，不在今日页时要重新加载当前页：go(state.page) 或 load()。
    只对饮食页 go("food") 的写法不算（缺口月历不会被重新加载）。"""
    code = strip_js_comments(_read(STATIC / "app.js"))
    assert _finish_reload_problems(code, call) == []


def _me_today_before_sync_status(code: str) -> list[str]:
    bodies = _function_bodies(code)
    if "load" not in bodies:
        return ["app.js 里找不到 load()"]
    body = bodies["load"]
    sync = re.search(r"(?<![\w$.])setSyncStatus\s*\(", body)
    if not sync:
        return ["load() 里找不到 setSyncStatus(…) 调用"]
    blocks = _blocks(body)
    problems, found = [], 0
    for m in re.finditer(r"\bapi\s*\.\s*today\s*\(", body):
        # 包住这次调用的各层 { }，取它们前面的条件（到上一个 ; { } 为止），看是不是「我的」页
        heads = [
            body[: b[0]].rsplit(";", 1)[-1].rsplit("}", 1)[-1].rsplit("{", 1)[-1]
            for b in blocks
            if b[0] < m.start() < b[1]
        ]
        if not any(re.search(r"""\bp\s*===?\s*["'`]me["'`]""", h) for h in heads):
            continue
        found += 1
        if m.start() < sync.start():
            problems.append(
                "「我的」页的 api.today() 在 setSyncStatus(…) 之前，会被它清掉的缓存冲掉"
            )
    if not found:
        problems.append('load() 里找不到「我的」页（p === "me"）调用 api.today() 的代码')
    return problems


def test_me_page_loads_today_after_sync_status() -> None:
    """Codex PR 65：首次进入「我的」页且已有补拉完成记录时，setSyncStatus() 会清掉数据缓存
    （含 todayCache），之前加载的今天数据被清掉，「手表校正」一行不显示。load() 里「我的」页
    （p === "me"）给手表校正加载 api.today() 的代码要在 setSyncStatus(…) 调用之后。"""
    code = strip_js_comments(_read(STATIC / "app.js"))
    assert _me_today_before_sync_status(code) == []


def _me_correction_problems(code: str) -> list[str]:
    bodies = _function_bodies(code)
    rows = [n for n, b in bodies.items() if "手表校正" in text_of(b)]
    # 只看最内层：render() 里调用 correctionRow(state) 时不算 render 本身渲染这一行
    rows = [n for n in rows if not any(o != n and bodies[o] in bodies[n] for o in rows)]
    if not rows:
        return ["pages/me.js 里找不到渲染「手表校正」的具名函数"]
    return [
        f"{n} 从 todayCache 取校正数据" for n in rows if re.search(r"\btodayCache\b", bodies[n])
    ]


def test_me_correction_row_not_from_today_cache() -> None:
    """Codex PR 65：「我的」页改减重目标后 foodChanged() 清空 todayCache（同步完成触发
    clearDataCaches() 也一样），「手表校正」一行就消失。me.js 渲染「手表校正」的代码
    不从 todayCache 取数据（校正数据单独存放）。"""
    code = strip_js_comments(_read(STATIC / ME))
    assert _me_correction_problems(code) == []


_CORRECTION_RESET = re.compile(
    r"\bstate\.correction\s*=(?!=)|\bdelete\s+state\.correction\b"
    r"|\bObject\.assign\s*\(\s*state\s*,[^;]*\bcorrection\s*:"
    r"|(?<![\w$.])freshData\s*\("
)


def _correction_cache_problems(code: str) -> list[str]:
    problems = []
    fresh = re.search(r"\bfreshData\s*=\s*\(\s*\)\s*=>\s*\(\s*\{", code)
    if not fresh:
        problems.append("app.js 里找不到 freshData = () => ({ … })")
    else:
        start = fresh.end() - 1
        obj = code[start : _match_brace(code, start) + 1]
        if not re.search(r"(?<![\w$.])correction\s*:", obj):
            problems.append("freshData() 里没有 correction（切换账号时重置的校正数据）")
    bodies = _function_bodies(code)
    for name in ("foodChanged", "clearDataCaches", "clearFoodCaches"):
        if name not in bodies:
            problems.append(f"找不到函数 {name}")
        elif _CORRECTION_RESET.search(bodies[name]):
            problems.append(f"{name} 会清掉 state.correction")
    return problems


def test_data_cache_clears_keep_correction() -> None:
    """Codex PR 65：手表校正存在 state.correction，只在切换账号（freshData）时重置。
    app.js 的 foodChanged、clearDataCaches、clearFoodCaches 的函数体都不清掉 state.correction
    （不赋值、不 delete、不 Object.assign 覆盖、不调用 freshData()）。只看这三个函数本身：
    它们会经 go() → load() 间接走到重新加载校正的代码，那是填充，不是清掉。"""
    code = strip_js_comments(_read(STATIC / "app.js"))
    assert _correction_cache_problems(code) == []


def _me_today_conditions(code: str) -> list[str]:
    """load() 里「我的」页调用 api.today() 的各层 if 条件（拼在一起）。"""
    body = _function_bodies(code)["load"]
    blocks = _blocks(body)
    out = []
    for m in re.finditer(r"\bapi\s*\.\s*today\s*\(", body):
        heads = [
            body[: b[0]].rsplit(";", 1)[-1].rsplit("}", 1)[-1].rsplit("{", 1)[-1]
            for b in blocks
            if b[0] < m.start() < b[1]
        ]
        if any(re.search(r"""\bp\s*===?\s*["'`]me["'`]""", h) for h in heads):
            out.append(" ".join(heads))
    return out


def test_me_refetches_correction_after_cache_cleared() -> None:
    """Codex PR 65：state.correction 保留后，补拉 / 同步完成 clearDataCaches() 清掉数据缓存，
    再进「我的」仍显示旧的校正（例如一直是「未启用」）。load() 里「我的」页（p === "me"）取
    api.today() 的条件要在 todayCache 被清空或 baseDay 失效时也成立（条件里看 todayCache /
    baseDay），不能只看 state.correction 是否为空。"""
    code = strip_js_comments(_read(STATIC / "app.js"))
    conds = _me_today_conditions(code)
    assert conds, 'load() 里找不到「我的」页（p === "me"）调用 api.today() 的代码'
    assert [c for c in conds if not re.search(r"\b(?:todayCache|baseDay)\b", c)] == []
