import { css } from "../charts.js";
import { REASON, ZONE_CLASS, ZONE_TEXT, esc, hm, localTime, ring, typeName } from "../util.js";

const n0 = (v) => (v == null ? "—" : Math.round(v).toLocaleString());
const md = (iso) => `${+iso.slice(5, 7)}月${+iso.slice(8, 10)}日`;

// 30 天"预计达成天数"迷你折线（没有值的天断开）
function spark(history) {
  const vals = history.map((h) => h.days).filter((v) => v != null);
  if (vals.length < 2) return "";
  const lo = Math.min(...vals), hi = Math.max(...vals), span = hi - lo || 1, n = history.length - 1;
  let d = "", pen = false;
  history.forEach((h, i) => {
    if (h.days == null) { pen = false; return; }
    const x = (i / n) * 120, y = 4 + (1 - (h.days - lo) / span) * 22;
    d += `${pen ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)} `; pen = true;
  });
  return `<svg class="spark" viewBox="0 0 120 30" aria-hidden="true"><path d="${d}" fill="none" stroke="${css("--accent")}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/></svg>`;
}

function progressCard(wp) {
  const head = `距目标 ${wp.target_kg} kg 还差 <b>${wp.remaining_kg == null ? "—" : Math.max(0, wp.remaining_kg).toFixed(1)}</b> kg`;
  const body = wp.reason === "goal_reached" ? '<p class="advice">已达成目标体重</p>'
    : wp.reason === "insufficient_days" ? `<p class="reason">记录满 7 天后显示预计时间（目前 ${wp.complete_days} 天）</p>`
    : wp.reason === "not_losing" ? '<p class="reason">按最近节奏体重不会下降</p>'
    : wp.days > 3650 || !wp.eta ? '<p class="reason">按最近节奏需要超过 10 年，缺口太小了</p>'
    : `<div class="row"><span>按最近节奏约 <span class="big">${wp.days}</span> 天<span class="sub">（${md(wp.eta)}）</span></span>${wp.delta_vs_yesterday == null ? "" : wp.delta_vs_yesterday > 0 ? `<span class="pill good">比昨天 ↓${wp.delta_vs_yesterday} 天</span>` : wp.delta_vs_yesterday < 0 ? `<span class="pill warn">比昨天 ↑${-wp.delta_vs_yesterday} 天</span>` : '<span class="pill">持平</span>'}</div>`;
  return `<section class="card" id="d-progress"><h2>减重进度</h2><p>${head}</p>${body}${spark(wp.history)}</section>`;
}

function deficitCard(en, isToday) {
  const est = isToday ? "预计消耗" : "消耗";
  const left = en.remaining_deficit;
  const room = en.remaining_kcal;
  const how = left == null ? "" : left <= 0 ? (isToday && room > 0 ? `<p class="advice">已达标，还可以再吃 ${n0(room)} kcal</p>` : '<p class="advice">今日缺口目标已完成</p>')
    : `<p class="sub">还差 <b>${n0(left)}</b>：少吃 ${n0(left)} kcal，或多走约 ${n0(en.steps_equiv)} 步（${en.walk_minutes} 分钟）</p>`;
  const eatBack = en.eat_back_kcal > 0 ? `<p class="sub">今天运动多消耗 ${n0(en.extra_exercise_kcal)} → 可多吃 ${n0(en.eat_back_kcal)}</p>` : "";
  return `<section class="card" id="d-deficit"><h2>今日缺口</h2>
    <div><span class="big">${n0(en.deficit_today)}</span> <span class="sub">/ 目标 ${n0(en.target_deficit)} kcal</span></div>
    <div class="metrics">
      <div class="metric"><span class="k">已吃</span><span class="v">${n0(en.intake_kcal)} <small>kcal</small></span><span class="act-meta">建议 ${n0(en.suggested_kcal)}</span></div>
      <div class="metric"><span class="k">${est}</span><span class="v">${n0(en.projected_burn)} <small>kcal</small></span>${isToday ? '<span class="act-meta">估算</span>' : ""}</div>
    </div>
    ${how}${eatBack}
    ${en.floor_applied ? '<p class="reason">目标减重速度过快，已按安全下限给出建议</p>' : ""}
    <button class="more" data-goto-food>记录饮食</button></section>`;
}

export function render(state, t) {
  const wp = t.weight_progress;
  const rec = t.recovery, st = t.strain, z = rec.zone;
  const zc = ZONE_CLASS[z] || "warn";
  const item = (id, html, name) => `<a class="ring-item" href="#d-${id}" data-jump="d-${id}">${html}<span class="ring-name">${name}</span></a>`;
  const showFood = state.me.settings.show_food;
  const rings = [
    item("rec", ring(rec.score, 100, css("--" + zc), rec.score == null ? "—" : `${rec.score}<small>%</small>`), "恢复"),
    item("strain", ring(st.score, 21, css("--strain"), st.score ?? "—"), "负荷"),
    item("sleep", ring(t.sleep_score, 100, css("--sleep"), t.sleep_score ?? "—"), "睡眠"),
  ];
  const en = t.energy;
  if (showFood) {
    // 缺口环：已吃 ÷ 今日可吃额度（建议摄入，已含吃回）；中间"还可吃 X"，吃超了变红（规格 A3）
    const budget = en?.suggested_kcal, left = en?.remaining_kcal, over = left != null && left < 0;
    const text = budget == null ? "—" : `<small class="pre">${over ? "超出" : "还可吃"}</small>${Math.round(Math.abs(left)).toLocaleString()}`;
    rings.push(item("deficit", ring(budget ? en.intake_kcal : null, budget || 1, css(over ? "--bad" : "--good"), text), "缺口"));
  }

  const [hlo, hhi] = rec.hrv_range || [];
  const [rlo, rhi] = rec.rhr_range || [];
  const hrvPill = t.hrv == null ? "" : hlo == null ? '<span class="pill warn">基线建立中</span>'
    : t.hrv < hlo ? `<span class="pill bad">低于基线 ${Math.round(hlo)}–${Math.round(hhi)}</span>`
    : t.hrv > hhi ? `<span class="pill good">高于基线 ${Math.round(hlo)}–${Math.round(hhi)}</span>`
    : `<span class="pill good">在基线 ${Math.round(hlo)}–${Math.round(hhi)} 内</span>`;
  const rhrPill = t.resting_hr == null || rlo == null ? ""
    : t.resting_hr > rhi ? `<span class="pill warn">比平时高 ${Math.round(t.resting_hr - (rlo + rhi) / 2)}</span>`
    : `<span class="pill good">正常</span>`;
  const advice = rec.score == null ? `<p class="reason">${REASON[rec.reason] || "暂无数据"}</p>`
    : `<p class="advice">${z === "green" ? "状态不错，可以安排较高强度的训练。" : z === "yellow" ? "状态一般，适合正常强度的训练。" : "身体还在恢复，今天以休息或轻松活动为主。"}</p>`;

  const target = t.strain_target;
  const acts = t.activities.map((a) => {
    const lt = localTime(a.start_utc), [name, ico] = typeName(a.type);
    return `<button class="act-row" data-goto-act="${esc(a.id)}"><span class="act-ico">${ico}</span><span><b>${name}</b><br><span class="act-meta">${lt.hm} · ${Math.round((a.duration_s || 0) / 60)} 分钟 · ♥ ${a.avg_hr ?? "—"}</span></span><span class="act-r"><span class="num">${a.strain != null ? "+" + a.strain : "—"}</span><br><span class="act-meta">${a.kcal ?? "—"} kcal</span></span></button>`;
  }).join("") || '<p class="reason">今天还没有运动记录</p>';
  const other = st.other_score;

  const stg = t.sleep_stages || {};
  const tot = ["deep", "rem", "light", "awake"].reduce((s, k) => s + (stg[k] || 0), 0) || 1;
  const sleepTimes = t.sleep_start_utc ? `入睡 ${localTime(t.sleep_start_utc).hm} · 起床 ${localTime(t.sleep_end_utc).hm}` : "";

  return `
  <div class="page-head"><h1>${t.day === state.baseDay ? "今日" : t.day.slice(5).replace("-", "月") + "日"}</h1>
    <div class="seg" role="group" aria-label="选择日期">${[[2, "前日"], [1, "昨日"], [0, "今天"]].map(([b, name]) => {
      const d = new Date(state.baseDay + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() - b);
      return `<button data-day-back="${b}" aria-pressed="${d.toISOString().slice(0, 10) === t.day}">${name}</button>`;
    }).join("")}</div></div>
  <section class="card rings" aria-label="今日概览" style="grid-template-columns:repeat(${rings.length},minmax(0,1fr))">${rings.join("")}</section>
  <div class="grid today">
    <section class="card" id="d-rec">
      <h2>恢复详情</h2>
      ${rec.score != null ? `<div class="row"><span class="pill ${zc}">${ZONE_TEXT[z]} · ${rec.score}%</span>${rec.alerts.includes("resp_elevated") ? '<span class="pill warn">呼吸频率偏高，注意是否生病</span>' : ""}</div>` : ""}
      ${advice}
      <div class="metrics">
        <div class="metric"><span class="k">夜间 HRV</span><span class="v">${t.hrv ?? "—"} <small>ms</small></span>${hrvPill}</div>
        <div class="metric"><span class="k">静息心率</span><span class="v">${t.resting_hr ?? "—"} <small>bpm</small></span>${rhrPill}</div>
        <div class="metric"><span class="k">呼吸频率</span><span class="v">${t.resp ?? "—"} <small>次/分</small></span></div>
      </div>
    </section>
    <section class="card" id="d-strain">
      <h2>负荷与今日运动</h2>
      ${st.load_ratio > 1.5 ? `<p class="reason" style="color:var(--warn)">最近 7 天加量较猛（负荷比 ${st.load_ratio}），注意恢复</p>` : ""}
      ${st.score == null ? `<p class="reason">${REASON[st.reason] || "暂无数据"}</p>` : `
      <div class="row"><span><span class="big">${st.score}</span> <span class="sub">/ 21</span></span>${target ? `<span class="pill ${zc}">今日建议 ${target[0]}–${target[1]}</span>` : ""}</div>
      <div class="meter" style="margin:10px 0 4px"><i style="width:${st.score / 21 * 100}%;background:var(--strain)"></i>${target ? `<span class="target" style="left:${target[0] / 21 * 100}%;width:${(target[1] - target[0]) / 21 * 100}%"></span>` : ""}</div>
      <div class="legend">${target ? "<span>竖线范围 = 建议区间</span>" : ""}${other != null ? `<span>日常活动 ${other} · 运动 ${(st.score - other).toFixed(1)}</span>` : ""}</div>`}
      <div style="margin-top:8px">${acts}</div>
    </section>
    <section class="card" id="d-sleep">
      <h2>昨晚睡眠</h2>
      ${t.sleep_hours == null ? '<p class="reason">昨晚没有睡眠数据</p>' : `
      <div class="row"><span class="big">${hm(t.sleep_hours)}</span>${t.sleep_score != null ? `<span class="pill ${t.sleep_score >= 80 ? "good" : t.sleep_score >= 60 ? "warn" : "bad"}">睡眠分 ${t.sleep_score}</span>` : ""}</div>
      <p class="sub">${sleepTimes}</p>
      <div class="stages">
        <span style="flex:${stg.deep || 0};background:var(--st-deep)"></span><span style="flex:${stg.rem || 0};background:var(--st-rem)"></span><span style="flex:${stg.light || 0};background:var(--st-light)"></span><span style="flex:${stg.awake || 0};background:var(--warn)"></span>
      </div>
      <div class="legend"><span><i style="background:var(--st-deep)"></i>深睡 ${hm((stg.deep || 0) / 3600)}</span><span><i style="background:var(--st-rem)"></i>REM ${hm((stg.rem || 0) / 3600)}</span><span><i style="background:var(--st-light)"></i>浅睡 ${hm((stg.light || 0) / 3600)}</span><span><i style="background:var(--warn)"></i>清醒 ${Math.round((stg.awake || 0) / 60)}m</span></div>`}
      <p class="sub">今晚建议睡 <b>${hm(t.sleep_need_hours)}</b></p>
    </section>
    ${showFood && wp && wp.reason !== "no_goal" ? progressCard(wp) : ""}
    ${showFood && en ? deficitCard(en, t.day === state.baseDay) : ""}
  </div>`;
}
