# ruff: noqa: E501  （诊断脚本，输出表格行较长）
"""体重趋势 / 每周速度 / 预计达成 一次性诊断。

用法（容器终端里，GARMIN_DB_PATH 已由镜像设为 /data/garmin.db）：
    python /data/weight_check.py <账号名> [列出称重的天数，默认 60]

安全：脚本先用 sqlite 备份接口把正式库复制到临时文件，之后只读写这份副本，
运行结束自动删除；正式库只被读取一次（备份），不会被修改。
"""

import math
import os
import sqlite3
import statistics
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from garmin_recovery.metrics.energy import ema
from garmin_recovery.report.energy import _Energy, weight_trend
from garmin_recovery.storage.db import Store

if len(sys.argv) < 2:
    sys.exit(__doc__)
NAME = sys.argv[1]
LIST_DAYS = int(sys.argv[2]) if len(sys.argv) > 2 else 60

# ---------------------------------------------------------------- 复制数据库
src = sqlite3.connect(f"file:{os.environ['GARMIN_DB_PATH']}?mode=ro", uri=True)
tmpdir = tempfile.mkdtemp()
copy_path = os.path.join(tmpdir, "copy.db")
dst = sqlite3.connect(copy_path)
src.backup(dst)
src.close()
dst.close()

findings: list[str] = []


def fmt(v, nd=2):
    return "-" if v is None else (f"{v:.{nd}f}" if isinstance(v, float) else str(v))


try:
    store = Store(copy_path)
    acc = store.get_account(NAME)
    if acc is None:
        sys.exit(f"没有账号 {NAME}")
    aid, zone = acc.id, ZoneInfo(acc.timezone)
    today = datetime.now(zone).date()
    db = store.db

    def parse_ts(ts: str) -> datetime:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(UTC)

    # ============================================================ 一、所有称重
    print(f"# 账号 {NAME}（id={aid}，时区 {acc.timezone}），今天 {today}\n")
    print("## 一、称重明细（每天只选本地时间最早的一条，同一时刻手动优先）")
    entries = [
        (parse_ts(t), 1, kg, "garmin")
        for t, kg in db.execute(
            "SELECT ts_utc, weight_kg FROM weigh_in WHERE account_id = ?", (aid,)
        )
    ]
    entries += [
        (parse_ts(t), 0, kg, "手动")
        for t, kg in db.execute(
            "SELECT ts_utc, weight_kg FROM manual_weigh_in WHERE account_id = ?", (aid,)
        )
    ]
    entries = sorted(e for e in entries if e[2] is not None)
    if not entries:
        sys.exit("这个账号没有任何称重")
    best: dict = {}
    per_day: dict = {}
    for e in entries:
        d = e[0].astimezone(zone).date()
        per_day.setdefault(d, []).append(e)
        if d not in best or e[:2] < best[d][:2]:
            best[d] = e
    w = {d: e[2] for d, e in best.items()}
    first = min(w)
    alldays = [first + timedelta(days=i) for i in range((today - first).days + 1)]
    trend = dict(zip(alldays, ema([w.get(d) for d in alldays]), strict=True))
    sel = sorted(w)

    print("本地时间          来源    体重    选用  趋势    备注")
    start_list = today - timedelta(days=LIST_DAYS - 1)
    for e in entries:
        lt = e[0].astimezone(zone)
        d = lt.date()
        if d < start_list:
            continue
        used = best[d] is e
        note = []
        if used:
            i = sel.index(d)
            nb = [w[x] for x in sel[max(0, i - 3) : i] + sel[i + 1 : i + 4]]
            if len(nb) >= 2:
                med = statistics.median(nb)
                if abs(e[2] - med) >= 1.5:
                    note.append(f"异常？与前后中位数差 {e[2] - med:+.1f}")
                    findings.append(
                        f"{d} 的{e[3]}称重与前后相差 {e[2] - med:+.1f} kg，可能是误称/误填"
                    )
            if i > 0 and e[2] > w[sel[i - 1]]:
                note.append("比上一次重")
        if len(per_day[d]) > 1 and used:
            others = [x[2] for x in per_day[d] if x is not e]
            note.append(f"当天还有 {len(others)} 条")
            if min(others) < e[2] - 0.3:
                findings.append(
                    f"{d} 选用了 {lt:%H:%M} 的那条，但当天还有更轻的读数（差 {e[2] - min(others):.1f} kg）"
                )
        print(
            f"{lt:%Y-%m-%d %H:%M}  {e[3]:<6} {e[2]:>6.2f}  {'✓' if used else ' '}    "
            f"{fmt(trend.get(d)) if used else '':<6}  {'；'.join(note)}"
        )

    up_days = [
        d
        for d in alldays[1:]
        if trend[d] is not None
        and trend[d - timedelta(days=1)] is not None
        and trend[d] > trend[d - timedelta(days=1)] + 1e-9
    ]
    if up_days:
        findings.append(
            f"趋势线有 {len(up_days)} 天是上升的，最近一次 {up_days[-1]}（当天选用的称重比趋势值高）"
        )
    last_d = sel[-1]
    lag = trend[today] - w[last_d]
    print(f"\n最新称重 {last_d} {w[last_d]:.2f}，今天趋势 {trend[today]:.2f}（滞后 {lag:+.2f} kg）")
    gaps = [(b - a).days for a, b in zip(sel, sel[1:], strict=False)]
    if gaps:
        print(f"称重天数 {len(sel)}，平均间隔 {statistics.mean(gaps):.1f} 天")
    if lag > 0.5:
        findings.append(
            f"趋势比最新称重高 {lag:.2f} kg：趋势线只在称重日移动 25%，隔天称时滞后明显"
        )

    # ============================================================ 二、每周速度
    print("\n## 二、体重页'每周速度'对比")
    print("窗口  显示每周  区间变化  窗口内首末称重          按首末称重每周  按回归每周")
    for n in (7, 30, 90):
        start = today - timedelta(days=n - 1)
        s = weight_trend(store, aid, start, today)["summary"]
        inwin = [d for d in sel if d >= start]
        raw = reg = None
        if len(inwin) >= 2 and (inwin[-1] - inwin[0]).days:
            raw = (w[inwin[-1]] - w[inwin[0]]) / (inwin[-1] - inwin[0]).days * 7
            xs = [(d - inwin[0]).days for d in inwin]
            reg = statistics.linear_regression(xs, [w[d] for d in inwin]).slope * 7
        span = f"{inwin[0]}~{inwin[-1]}" if inwin else "-"
        print(
            f"{n:>3}天  {fmt(s['weekly_rate_kg']):>8}  {fmt(s['change_kg']):>8}  {span:<22}  "
            f"{fmt(raw):>12}  {fmt(reg):>10}"
        )
        if (
            reg is not None
            and s["weekly_rate_kg"] is not None
            and reg < 0
            and s["weekly_rate_kg"] > reg / 2
        ):
            findings.append(
                f"{n} 天窗口显示每周 {s['weekly_rate_kg']:+.2f}，按称重回归是 {reg:+.2f}，"
                f"不到一半（除以窗口总天数 + 趋势滞后）"
            )

    # ============================================================ 三、手表校正系数 c（energy-simple 1）
    from garmin_recovery.metrics.energy import bmr_mifflin, day_fraction, target_deficit

    e = _Energy(store, aid, today - timedelta(days=60), today)
    print("\n## 三、手表校正系数 c（每周一算一次，最近 8 周）")
    print(f"开始日（第一条饮食记录）：{e.start_day}")
    print(
        "周一        c      原因                    窗口                     记全 称重 跨度  平均摄入 每周速度 实际消耗 手表平均 原始比值"
    )
    monday = today - timedelta(days=today.weekday())
    for k in range(7, -1, -1):
        m = monday - timedelta(days=7 * k)
        c = e.correction_for(m)
        rw = c["rate_kg_per_week"]
        print(
            f"{m}  {c['c']:.3f}{'*' if c['clamped'] else ' '} {str(c['reason'] or '已启用'):<22} "
            f"{c['window_start']}~{c['window_end']}  {c['logged_days']:>3} {c['weigh_ins']:>4} {c['span_days']:>4}  "
            f"{fmt(c['avg_intake'], 0):>7} {fmt(None if rw is None else rw, 2):>7} "
            f"{fmt(c['implied_burn'], 0):>7} {fmt(c['avg_watch'], 0):>7} {fmt(c['raw_ratio'], 3):>7}"
        )
    cur = e.correction_for(today)
    print(f"本周一句话：{cur['sentence']}")
    if cur["reason"]:
        findings.append(f"校正未启用（{cur['reason']}）：{cur['sentence']}")
    elif cur["clamped"]:
        findings.append(f"校正已到上限（原始比值 {cur['raw_ratio']:.2f}），请检查 Garmin 资料")

    # ============================================================ 四、预计达成（energy-simple 2）
    print("\n## 四、预计达成（剩余 ÷ 最近 4 周有效称重的回归速度；称重不够时按计划）")
    r = e.eta(today)
    ex = e.explain(today)
    print(
        f"目标 {fmt(r['target_kg'])}，趋势 {fmt(r['trend_kg'])}，剩余 {fmt(r['remaining_kg'])}；"
        f"模式 {r['mode']}，每周速度 {fmt(r['rate_kg_per_week'], 3)}，计划 {r['plan_rate_kg']}；"
        f"→ {r['days']} 天（{r['eta']}，{r['reason'] or '正常'}{'，early' if r['note'] else ''}）"
    )
    for wi in ex["weigh_ins"]:
        print(f"  {wi['day']}  {wi['kg']:.2f}  {'用' if wi['used'] else '排除（可疑）'}")
    if (
        r["mode"] == "actual"
        and r["remaining_kg"]
        and r["rate_kg_per_week"]
        and r["rate_kg_per_week"] < 0
    ):
        hand = math.ceil(round(r["remaining_kg"] / (-r["rate_kg_per_week"] / 7), 6))
        ok = abs(hand - (r["days"] or 0)) <= 1
        print(
            f"手算核对：{r['remaining_kg']:.3f} ÷ ({-r['rate_kg_per_week']:.3f} ÷ 7) ≈ {hand} 天 → {'OK' if ok else '不一致'}"
        )
        if not ok:
            findings.append("预计达成手算与显示不一致")
    findings.append(f"预计达成：{r['mode']} 模式 {r['days']} 天（{r['reason'] or '正常'}）")

    # ============================================================ 五、达成判定：PR A 口径 vs 简化口径
    print(
        "\n## 五、达成判定：PR A 口径（公式基础代谢 S' − 摄入，k 按 1）vs 简化口径（c × 手表 − 摄入）"
    )
    prof = (store.query(aid, "profile") or [{}])[0]
    height, birth = prof.get("height_cm"), prof.get("birth_year")
    dd = target_deficit(e.rate)
    counts = {"旧达成": 0, "新达成": 0, "旧→新未达成": 0, "旧未→新达成": 0, "待确认": 0}
    print("日期        摄入  手表W  c      旧缺口 新缺口 旧 新 锁定")
    for d in e._past(today, 60):
        if not e.complete(d):
            continue
        st = e.stats.get(d) or {}
        intake = e.intake(d) or 0.0
        fml = bmr_mifflin(
            e.trend.get(d), height, None if birth is None else d.year - int(birth), e.sex
        )
        frac = day_fraction(st.get("bmr_kcal"), e.b_ref(d))
        old_sp = None
        if (
            st.get("steps") is not None
            and st.get("active_kcal") is not None
            and frac is not None
            and frac >= 0.9
        ):
            old_sp = st["active_kcal"] + (fml if fml is not None else (e.b_ref(d) or 0)) * frac
        old_def = None if old_sp is None else old_sp - intake
        new_def = e.deficit(d, None)
        old_met = old_def is not None and old_def >= dd - 1e-9
        new_met = e.met(d, today)
        counts["旧达成"] += old_met
        counts["新达成"] += new_met is True
        counts["待确认"] += new_met == "pending"
        counts["旧→新未达成"] += old_met and new_met is False
        counts["旧未→新达成"] += (not old_met) and new_met is True
        mark = {True: "✓", False: "✗", None: "-", "pending": "?"}
        w_ = e.watch(d, False)
        print(
            f"{d}  {intake:>5.0f} {fmt(None if w_ is None else round(w_)):>6} {e.k(d):.3f} "
            f"{fmt(None if old_def is None else round(old_def)):>6} {fmt(None if new_def is None else round(new_def)):>6} "
            f"{mark[old_met]}  {mark[new_met]}  {'锁' if d in e.finishes else ''}"
        )
    print("统计（最近 60 天完整日）：" + "，".join(f"{k} {v}" for k, v in counts.items()))
    findings.append("达成判定（最近 60 天）：" + "，".join(f"{k} {v}" for k, v in counts.items()))

    # ============================================================ 结论
    print("\n## 自动发现")
    for f in findings or ["（没有发现明显问题）"]:
        print(f"- {f}")
finally:
    try:
        os.remove(copy_path)
        for ext in ("-wal", "-shm"):
            if os.path.exists(copy_path + ext):
                os.remove(copy_path + ext)
        os.rmdir(tmpdir)
    except OSError:
        pass
