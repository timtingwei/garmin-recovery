# ruff: noqa: E501  （诊断脚本，输出表格行较长）
"""体重趋势 / 每周速度 / 预计达成 一次性诊断。

用法（容器终端里，GARMIN_DB_PATH 已由镜像设为 /data/garmin.db）：
    python /data/weight_check.py <账号名> [列出称重的天数，默认 60]

安全：脚本先用 sqlite 备份接口把正式库复制到临时文件，之后只读写这份副本，
运行结束自动删除；正式库只被读取一次（备份），不会被修改。
"""

import os
import sqlite3
import statistics
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from garmin_recovery.metrics.energy import ema
from garmin_recovery.report.energy import ETA_DAYS, _Energy, weight_trend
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

    # ============================================================ 三、预计达成
    print("\n## 三、预计达成（预计天数 = (趋势 − 目标) × 7700 ÷ 过去 30 天平均缺口）")
    e = _Energy(store, aid, today - timedelta(days=ETA_DAYS + 30), today)
    r = e.eta(today)
    print(
        f"目标 {fmt(r['target_kg'])}，趋势 {fmt(r['trend_kg'])}，剩余 {fmt(r['remaining_kg'])}，"
        f"平均缺口 {fmt(r['avg_deficit'], 0)}，计入天数 {r['complete_days']}，"
        f"预计 {r['days']} 天 → {r['eta']}（{r['reason'] or '正常'}）"
    )
    print(
        f"资料：性别 {e.sex}，出生年 {e.birth_year}，身高 {e.height_cm}；目标每周 {e.goal.get('weekly_rate_kg')}"
    )
    if e.height_cm is None or e.birth_year is None or e.sex is None:
        findings.append(
            "个人资料不全（性别/出生年/身高），基础代谢公式会退回 Garmin 值或按男女平均计算"
        )

    print(
        "\n日期        记录完整 摄入  Garmin基代 公式基代 活动  S'(新消耗) 旧消耗  k      新缺口 旧缺口"
    )
    new_defs, old_defs, bmr_diff, dropped = [], [], [], 0
    for d in e._past(today, ETA_DAYS):
        st = e.stats.get(d, {})
        bmr, src_ = e.bmr(d)
        sp = e.s_prime(d, False)
        k, why = e.calibration_for(d)
        intake = e.intake(d)
        nd = e.day_deficit(d)
        gb, ac = st.get("bmr_kcal"), st.get("active_kcal")
        old = None if gb is None or ac is None else gb + ac
        od = None if not e.complete(d) or old is None or intake is None else old - intake
        if nd is not None:
            new_defs.append(nd)
        if od is not None:
            old_defs.append(od)
            if nd is None:
                dropped += 1
        if gb is not None and bmr is not None and src_ == "formula":
            bmr_diff.append(bmr - gb)
        print(
            f"{d}  {'是' if e.complete(d) else '否':<6} {fmt(intake, 0):>5} {fmt(gb):>8} "
            f"{fmt(None if bmr is None else round(bmr)):>6}({src_[0]}) {fmt(ac):>5} {fmt(None if sp is None else round(sp)):>8} "
            f"{fmt(old):>6}  {k:.2f}{'*' if why else ' '} {fmt(None if nd is None else round(nd)):>6} "
            f"{fmt(None if od is None else round(od)):>6}"
        )

    avg_new = statistics.mean(new_defs) if new_defs else None
    avg_old = statistics.mean(old_defs) if old_defs else None
    print(
        f"\n平均缺口：新口径 {fmt(avg_new, 0)}（{len(new_defs)} 天）；旧口径近似 {fmt(avg_old, 0)}（{len(old_defs)} 天）"
    )
    if bmr_diff:
        md = statistics.mean(bmr_diff)
        print(f"公式基代 − Garmin 基代 平均 {md:+.0f} kcal/天")
        if md < -50:
            findings.append(
                f"公式基础代谢比 Garmin 平均低 {-md:.0f} kcal/天，每天缺口相应变小，预计日期推后"
            )
    if dropped:
        findings.append(f"{dropped} 天因手表数据不完整（S' 为空）不再计入平均缺口")
    rem = r["remaining_kg"]
    if rem and rem > 0:
        if avg_old and avg_old > 0:
            dd = round(rem * 7700 / avg_old)
            print(f"按旧口径近似：{dd} 天 → {today + timedelta(days=dd)}")
            if r["days"]:
                findings.append(f"预计达成：新口径 {r['days']} 天，旧口径近似 {dd} 天")
        rem_latest = w[last_d] - (r["target_kg"] or 0)
        if avg_new and avg_new > 0:
            dl = round(rem_latest * 7700 / avg_new)
            print(
                f"剩余改用最新称重（{rem_latest:.2f} kg）：{dl} 天 → {today + timedelta(days=dl)}"
            )
        recent = [d for d in sel if d >= today - timedelta(days=27)]
        if len(recent) >= 3 and (recent[-1] - recent[0]).days >= 7:
            xs = [(d - recent[0]).days for d in recent]
            slope = statistics.linear_regression(xs, [w[d] for d in recent]).slope
            if slope < 0:
                ds = round(rem_latest / -slope)
                print(
                    f"按最近 4 周称重回归速度（{slope * 7:+.2f} kg/周）：{ds} 天 → {today + timedelta(days=ds)}"
                    f"（前几周含较多水分，偏乐观）"
                )
            print(f"称重反推每天缺口 ≈ {-slope * 7700:.0f} kcal，对比记录算出的 {fmt(avg_new, 0)}")
    if any(e.calibration_for(d)[1] for d in [today - timedelta(days=1)]):
        findings.append(
            f"校准系数未启用（{e.calibration_for(today - timedelta(days=1))[1]}），实际体重变化还没用来修正消耗"
        )

    # ============================================================ 四、达成判定新旧对照（deficit-unify）
    print("\n## 四、达成判定：旧口径（P = k×(S'−E) + Ē + r×(E−Ē)）vs 新口径（统一缺口 k×S' − 摄入）")
    from garmin_recovery.metrics.energy import target_deficit

    e4 = _Energy(store, aid, today - timedelta(days=60 + ETA_DAYS), today)
    dd_target = target_deficit(e4.rate)
    r_pct = e4.pct / 100
    counts = {"旧达成": 0, "新达成": 0, "旧达成→新未达成": 0, "旧未达成→新达成": 0, "待确认": 0}
    print("日期        完整 摄入  E     Ē     旧缺口 新缺口 旧 新 锁定")
    for d in e4._past(today, 60):
        if not e4.complete(d):
            continue
        sp, intake = e4.s_prime(d, False), e4.intake(d) or 0.0
        ex, usual, k = e4.exercise.get(d, 0.0), e4.usual_exercise(d), e4.k(d)
        old_p = None
        if sp is not None:
            old_p = k * (sp - ex) + (ex if usual is None else usual + r_pct * (ex - usual))
        old_def = None if old_p is None else old_p - intake
        new_def = e4.deficit(d, None)
        old_met = old_def is not None and old_def >= dd_target - 1e-9
        new_met = e4.met(d, today)
        locked = d in e4.finishes
        counts["旧达成"] += old_met
        counts["新达成"] += new_met is True
        counts["待确认"] += new_met == "pending"
        counts["旧达成→新未达成"] += old_met and new_met is False
        counts["旧未达成→新达成"] += (not old_met) and new_met is True
        mark = {True: "✓", False: "✗", None: "-", "pending": "?"}
        print(
            f"{d}  是   {intake:>5.0f} {ex:>5.0f} {fmt(usual, 0):>5} "
            f"{fmt(None if old_def is None else round(old_def)):>6} "
            f"{fmt(None if new_def is None else round(new_def)):>6} "
            f"{mark[old_met]}  {mark[new_met]}  {'锁' if locked else ''}"
        )
    print("统计（最近 60 天完整日）：" + "，".join(f"{k} {v}" for k, v in counts.items()))
    if counts["旧达成→新未达成"]:
        findings.append(
            f"最近 60 天有 {counts['旧达成→新未达成']} 天旧口径判达成、新口径判未达成"
            "（多为休息日：旧口径按平时运动量计消耗）"
        )

    ex_ = e4.explain(today)
    cal = ex_["calibration"]
    print(
        f"\n预计达成 explain：剩余 {fmt(ex_['remaining_kg'])} kg × 7700 = {fmt(ex_['kcal_needed'], 0)}，"
        f"加权平均缺口 {fmt(ex_['avg_deficit'], 0)}（计入 {len(ex_['used'])} 天，不计入 {len(ex_['excluded'])} 天）"
        f" → {ex_['days']} 天；k = {cal['k']:.2f}（{cal['reason'] or '已启用'}），"
        f"最长连续记全 {cal['longest_run']}/{cal['need']} 天"
    )
    if cal["reason"]:
        findings.append(
            f"校准未启用：最近 28 天最长连续记全 {cal['longest_run']} 天，需要 {cal['need']} 天"
        )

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
