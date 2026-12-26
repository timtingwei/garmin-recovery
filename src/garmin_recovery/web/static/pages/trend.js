import { bars, css, kcal as kcalChart, line, niceRange, ticksFor, weight as weightChart } from "../charts.js";
import { avgDeficitInfo, calendarInfo, etaInfo, theoreticalInfo } from "../explain.js";
import { WK, hm } from "../util.js";

export const CHARTS = [["recovery", "恢复"], ["hrv", "HRV"], ["rhr", "静息心率"], ["sleep", "睡眠"], ["strain", "负荷"], ["kcal", "热量缺口"], ["deficit", "缺口月历"], ["weight", "体重"], ["eta", "预计达成"], ["activity_days", "运动频次"], ["health", "健康分"]];
const zoneColor = (v) => css(v >= 67 ? "--good" : v >= 34 ? "--warn" : "--bad");
const f1 = (v) => v == null ? "—" : (Math.round(v * 10) / 10).toString();
const f0 = (v) => v == null ? "—" : Math.round(v).toLocaleString();

function calendar(points, days) {
  const first = new Date(points[0].day + "T00:00:00");
  let cells = "";
  for (let i = 0; i < first.getDay(); i++) cells += '<div class="cell out"></div>';
  points.forEach((p) => {
    const d = +p.day.slice(8);
    if (p.value) {
      const m = Math.round(p.value / 60), op = 0.45 + Math.min(1, m / 90) * 0.55;
      cells += `<div class="cell on" style="background:color-mix(in srgb, var(--accent) ${Math.round(op * 100)}%, var(--surface-2))" data-tip="${p.day.slice(5).replace("-", "/")}　${m} 分钟 · ${p.kcal} kcal"><span class="d">${d}</span><span class="t">${m}′</span><span class="c">${p.kcal}</span></div>`;
    } else cells += `<div class="cell" data-tip="${p.day.slice(5).replace("-", "/")}　没有运动"><span class="d">${d}</span></div>`;
  });
  const dense = days > 30;
  return `<div class="cal-head">${WK.map((w) => `<span>${w}</span>`).join("")}</div><div class="cal ${dense ? "dense" : ""}">${cells}</div>
    <div class="legend" style="margin-top:8px"><span>格子颜色越深 = 运动时间越长</span>${dense ? "<span>90 天视图只显示颜色，切到 7/30 天可看时长和卡路里</span>" : "<span>上：时长（分钟）　下：消耗（kcal）</span>"}</div>`;
}

// 缺口月历（规格 3.3）：data = GET /api/deficit/calendar 的结果；sel = 点选的日期
const CAL_CLASS = { met: "ok", near: "near", missed: "miss", incomplete: "none", pending: "pend", no_data: "none", today: "today", future: "future" };
export function prevMonth(m) { const [y, mo] = m.split("-").map(Number); return mo === 1 ? `${y - 1}-12` : `${y}-${String(mo - 1).padStart(2, "0")}`; }
export function nextMonth(m) { const [y, mo] = m.split("-").map(Number); return mo === 12 ? `${y + 1}-01` : `${y}-${String(mo + 1).padStart(2, "0")}`; }

function dayDetail(d, D) {
  const name = `${+d.day.slice(5, 7)} 月 ${+d.day.slice(8)} 日`;
  if (d.status === "today") return `${name}（今天）：还没结束，结果明天出来`;
  if (d.status === "incomplete") return `${name}：饮食没记全，不计入`;
  if (d.status === "pending") return `${name}：待确认，手表数据还没同步完，暂时按达成算`;
  if (d.status === "no_data") return `${name}：这天没有手表消耗数据，不计入`;
  const ok = d.status === "met";
  // 点"今天吃完了"时锁定为达成的日子：即使后来的实际缺口不够也算达成，另外写出实际缺口（deficit-unify 3.4）
  if (ok && d.locked && d.deficit != null && d.deficit < D) {
    return `${name}：已点"今天吃完了"锁定达成 ✅<br><span class="reason">实际缺口 <b class="num">${f0(d.deficit)}</b>${calendarInfo(d)} / 目标 ${f0(D)}（按当晚的预计，吃的没超过额度）</span>`;
  }
  return `${name}：缺口 <b class="num">${f0(d.deficit)}</b>${calendarInfo(d)} / 目标 ${f0(D)} ${ok ? `✅ 达成${d.locked ? "（已锁定）" : ""}` : `· 差 ${f0(D - d.deficit)}`}`;
}

export function deficitCalendar(data, sel, nowMonth) {
  const [y, m] = data.month.split("-").map(Number), D = data.target_deficit, s = data.summary;
  const offset = (new Date(Date.UTC(y, m - 1, 1)).getUTCDay() + 6) % 7;
  let cells = ["一", "二", "三", "四", "五", "六", "日"].map((w) => `<div class="wd">${w}</div>`).join("") + "<div></div>".repeat(offset);
  for (const d of data.days) {
    const st = d.status, n = +d.day.slice(8), future = st === "future";
    const sub = st === "today" ? "今天" : st === "incomplete" ? "没记全" : st === "pending" ? "待确认" : st === "no_data" ? "无数据" : future ? "" : f0(d.deficit);
    cells += `<button class="c ${CAL_CLASS[st] || ""}${d.day === sel ? " sel" : ""}" ${future ? "disabled" : `data-cal-day="${d.day}"`} aria-label="${d.day}">${n}<small class="num">${sub}</small></button>`;
  }
  const pick = sel && data.days.find((d) => d.day === sel);
  const canNext = data.month < nowMonth, canPrev = data.month > "2020-01";
  return `<div class="dc-cal-head"><button data-cal-month="${prevMonth(data.month)}" aria-label="上个月" ${canPrev ? "" : "disabled"}>‹</button><b>${y} 年 ${m} 月</b><button data-cal-month="${nextMonth(data.month)}" aria-label="下个月" ${canNext ? "" : "disabled"}>›</button></div>
    <div class="dc-cal-sum">
      <div><b class="num">${s.met_days}<small> / ${s.complete_days}</small></b>达标天数</div>
      <div><b class="num">${s.best_streak}</b>本月最长连续</div>
      <div><b class="num">${(s.total_deficit_kcal / 7700).toFixed(1)}</b>累计缺口约 kg</div>
    </div>
    <div class="dc-cal">${cells}</div>
    <div class="legend" style="margin-top:10px"><span><i style="background:var(--good)"></i>达标</span><span><i style="background:color-mix(in srgb, var(--good) 25%, var(--surface))"></i>接近（≥70%）</span><span><i style="background:var(--surface-2)"></i>未达标</span><span><i style="border:1.5px dashed var(--line)"></i>没记全 / 无数据</span><span>待确认 = 数据还没同步完</span></div>
    <div class="dc-detail">${pick ? dayDetail(pick, D) : "点按某一天查看当天的缺口"}</div>
    <p class="reason">只统计饮食记全的日子。格子里的数字是当天的缺口（kcal），目标 ${f0(D)}。</p>`;
}

export function render(state, data) {
  const { chart, range } = state.trend;
  let title = "", body = "", stats = [], note = "";
  if (chart === "deficit") {
    title = "缺口月历：哪几天达到了缺口目标";
    body = data ? deficitCalendar(data, state.trend.calSel, state.trend.nowMonth) : '<div class="loading">加载中…</div>';
  } else if (!data) {
    body = '<div class="loading">加载中…</div>';
  } else {
    const p = data.points, s = data.summary;
    switch (chart) {
      case "recovery": title = "每日恢复分"; body = bars(p, 0, 100, [0, 33, 67, 100], zoneColor, undefined, (v) => `恢复 ${v}%`);
        stats = [["平均恢复", s.avg == null ? "—" : Math.round(s.avg) + "%"], ["绿色天数", s.green_days + " 天"], ["红色天数", s.red_days + " 天"]]; break;
      case "hrv": { title = "夜间 HRV（ms）与个人基线"; const [lo, hi] = niceRange(p.map((x) => x.value).concat(s.baseline_range || []));
        body = line(p, lo, hi, ticksFor(lo, hi), s.baseline_range, (v) => `HRV ${Math.round(v)} ms`);
        stats = [["平均", f1(s.avg) + " ms"], ["基线范围", s.baseline_range ? `${Math.round(s.baseline_range[0])}–${Math.round(s.baseline_range[1])} ms` : "建立中"], ["低于基线", `${s.below_baseline_days} / ${s.judged_days} 天`]]; break; }
      case "rhr": { title = "静息心率（bpm）"; const [lo, hi] = niceRange(p.map((x) => x.value));
        body = line(p, lo, hi, ticksFor(lo, hi), null, (v) => `静息心率 ${v} bpm`);
        stats = [["平均", f1(s.avg) + " bpm"], ["最低", (s.min ?? "—") + " bpm"], ["最高", (s.max ?? "—") + " bpm"]]; break; }
      case "sleep": { const base = state.me.settings.base_sleep_hours; title = "睡眠时长（小时）";
        body = bars(p, 0, 10, [0, 4, 6, 8, 10], (v) => css(v >= 7 ? "--accent" : "--warn"), (v) => v + "h", (v) => `睡眠 ${hm(v)}`);
        stats = [["平均", hm(s.avg)], ["不足 7 小时", s.short_days + " 天"], [`累计睡眠债（按 ${base}h）`, hm(s.sleep_debt_hours)]]; break; }
      case "strain": title = "每日负荷（0–21）"; body = bars(p, 0, 21, [0, 7, 14, 21], css("--strain"), undefined, (v) => `负荷 ${v}`);
        stats = [["平均负荷", f1(s.avg)], ["高负荷（≥14）", s.high_days + " 天"], ["最高", f1(s.max)]]; break;
      case "kcal": { title = "每日摄入、消耗与缺口（kcal）";
        body = kcalChart(p) + `<div class="legend" style="margin-top:8px"><span><i style="background:var(--burn)"></i>消耗（手表消耗 × 校正）</span><span><i style="background:var(--intake)"></i>摄入</span><span>浅色 = 没记全，不计入</span>${range <= 7 ? "<span>柱顶数字 = 当日缺口</span>" : ""}</div>`;
        stats = [["平均摄入", f0(s.avg_intake)], ["平均消耗", f0(s.avg_burn)], ["平均缺口", f0(s.avg_deficit) + avgDeficitInfo(p)], ["理论减重", (s.theoretical_kg == null ? "—" : s.theoretical_kg.toFixed(1) + " kg") + theoreticalInfo(p)], ["漏记", s.missing_days + " 天"]]; break; }
      case "weight": title = "体重（kg）：点为每次称重，线为趋势"; body = weightChart(p);
        stats = [["当前趋势", s.current_trend == null ? "—" : s.current_trend.toFixed(1) + " kg"], ["区间变化", s.change_kg == null ? "—" : (s.change_kg > 0 ? "+" : "") + s.change_kg.toFixed(1) + " kg"], ["每周速度", s.weekly_rate_kg == null ? "—" : (s.weekly_rate_kg > 0 ? "+" : "") + s.weekly_rate_kg.toFixed(2) + " kg"]];
        if (s.span_days != null) note = `<p class="reason">每周速度按 ${s.span_days} 天内 ${p.filter((x) => x.value != null).length} 次称重计算</p>`;
        break;
      case "eta": { title = "预计达成目标还需要的天数（剩余体重 ÷ 最近 4 周体重下降速度）";
        const ex = data.progress;
        note = ex && ex.days != null ? `<p class="reason">今天：${ex.mode === "plan" ? "按计划" : "按最近 4 周的速度"}约 ${ex.days} 天 ${etaInfo(ex)}</p>` : etaInfo(ex);
        if (ex?.note === "early") note += '<p class="reason">前几周含较多水分，通常偏快</p>';
        const vals = p.map((x) => x.value).filter((v) => v != null);
        if (!vals.length) { body = '<p class="reason">还没有预计天数：需要设置目标体重并至少称一次体重</p>'; break; }
        const [lo, hi] = niceRange(vals);
        body = line(p, lo, hi, ticksFor(lo, hi), null, (v) => `约 ${v} 天`);
        const last = [...p].reverse().find((x) => x.value != null);
        stats = [["最新", last ? last.value + " 天" : "—"], ["区间内最少", Math.min(...vals) + " 天"], ["区间内最多", Math.max(...vals) + " 天"]]; break; }
      case "health": { title = "每周健康习惯分（睡眠 50 + 锻炼 50）";
        // 总分为空但有一部分有效时（另一部分数据不足），柱高 = 那一部分，灰色显示（Codex PR 31）
        const pts = p.map((w) => ({ ...w, day: w.week_start, partial: w.total == null, value: w.total ?? w.sleep ?? w.exercise }));
        const f = (v) => (v == null ? "—" : v);
        const sleepTxt = (w) => w.sleep == null ? "睡眠数据不足" : `睡眠 ${w.sleep}（睡够 ${f(w.parts.sleep_enough)} 规律 ${f(w.parts.sleep_regular)}）`;
        const exTxt = (w) => w.exercise == null ? "锻炼数据不足" : `锻炼 ${w.exercise}（负荷达标 ${f(w.parts.strain_fit)} 运动量 ${f(w.parts.volume)}）`;
        body = bars(pts, 0, 100, [0, 25, 50, 75, 100], (v, w) => css(w.partial ? "--burn" : v >= 70 ? "--good" : v >= 50 ? "--warn" : "--bad"), undefined,
          (v, w) => `起的一周 ${w.partial ? "总分不足" : v + " 分"} · ${sleepTxt(w)} · ${exTxt(w)}`)
          + '<div class="legend" style="margin-top:8px"><span>柱 = 一周总分，点按看四个小项</span><span>灰色 = 只有一部分数据够打分</span><span>本周只算到昨天；数据少于 4 天不打分</span></div>';
        const last = [...p].reverse().find((w) => w.sleep != null || w.exercise != null);
        stats = last ? [["最近一周", last.total == null ? "数据不足" : last.total + " 分"], ["睡眠", f(last.sleep) + " / 50"], ["锻炼", f(last.exercise) + " / 50"], ["睡够了", f(last.parts.sleep_enough) + " / 30"], ["规律", f(last.parts.sleep_regular) + " / 20"], ["负荷达标", f(last.parts.strain_fit) + " / 30"], ["运动量", f(last.parts.volume) + " / 20"]] : [];
        break; }
      case "activity_days": title = "运动日历：每格显示时长和消耗"; body = calendar(p, range);
        stats = [["运动天数", `${s.active_days} / ${range} 天`], ["总时长", hm(s.total_duration_s / 3600)], ["总消耗", s.total_kcal.toLocaleString() + " kcal"], ["每周平均", f1(s.avg_active_days_per_week) + " 天"]]; break;
    }
  }
  const charts = CHARTS.filter(([k]) => state.me.settings.show_food || !["kcal", "deficit", "weight", "eta"].includes(k))
    .filter(([k]) => state.me.settings.show_recovery || !["recovery", "hrv", "strain"].includes(k));
  return `
  <div class="page-head"><h1>趋势</h1></div>
  ${chart === "deficit" ? "" : `<div class="toolbar"><div class="seg" role="group" aria-label="时间范围">${[7, 30, 90].map((r) => `<button data-range="${r}" aria-pressed="${range === r}">${r} 天</button>`).join("")}</div></div>`}
  <div class="chips" role="group" aria-label="图表">${charts.map(([k, t]) => `<button class="chip" data-chart="${k}" aria-pressed="${chart === k}">${t}</button>`).join("")}</div>
  <div class="grid trend" style="margin-top:12px">
    <section class="card chart"><h2>${title}</h2>${body}</section>
    ${stats.length ? `<section class="card"><h2>${range} 天汇总</h2><div class="stats">${stats.map(([k, v]) => `<div class="stat"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("")}</div>${note}</section>` : note ? `<section class="card">${note}</section>` : ""}
  </div>`;
}
