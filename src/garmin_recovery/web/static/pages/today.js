import { css } from "../charts.js";
import { deficitCard } from "../deficit.js";
import { etaInfo } from "../explain.js";
import { streakCard, todayMet } from "../streak.js";
import { REASON, ZONE_CLASS, ZONE_TEXT, esc, hm, localTime, ring, typeName } from "../util.js";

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

// 减重进度（energy-simple 2）：剩余 ÷ 最近 4 周体重下降速度；称重不够时按计划速度，并标明
function progressCard(wp) {
  const head = `距目标 ${wp.target_kg} kg 还差 <b>${wp.remaining_kg == null ? "—" : Math.max(0, wp.remaining_kg).toFixed(1)}</b> kg`;
  const plan = wp.mode === "plan" ? `<span class="sub">按计划每周 ${wp.plan_rate_kg} kg</span>` : "";
  const delta = wp.delta_vs_yesterday == null ? "" : wp.delta_vs_yesterday > 0 ? `<span class="pill good">比昨天 ↓${wp.delta_vs_yesterday} 天</span>` : wp.delta_vs_yesterday < 0 ? `<span class="pill warn">比昨天 ↑${-wp.delta_vs_yesterday} 天</span>` : '<span class="pill">持平</span>';
  const body = wp.reason === "goal_reached" ? '<p class="advice">已达成目标体重</p>'
    : wp.reason === "not_losing" ? `<p class="reason">最近 4 周体重没有下降，暂时算不出天数 ${etaInfo(wp.explain)}</p>`
    : wp.days == null ? '<p class="reason">需要至少一次称重才能估算</p>'
    : wp.days > 3650 || !wp.eta ? `<p class="reason">按现在的速度需要超过 10 年 ${etaInfo(wp.explain)}</p>`
    : `<div class="row"><span>${wp.mode === "plan" ? "按计划" : "按最近 4 周的速度"}约 <span class="big">${wp.days}</span> 天${etaInfo(wp.explain)}<span class="sub">（${md(wp.eta)}）</span></span>${delta}</div>${plan}`;
  const early = wp.note === "early" ? '<p class="reason">前几周含较多水分，通常偏快</p>' : "";
  return `<section class="card" id="d-progress"><h2>减重进度</h2><p>${head}</p>${body}${early}${spark(wp.history)}</section>`;
}

// 本周一到周日的状态（月历接口，按月缓存在 state.calCache）；还没加载完时返回 null
export function weekOf(day, baseDay, calCache) {
  const d0 = new Date(day + "T00:00:00Z");
  d0.setUTCDate(d0.getUTCDate() - ((d0.getUTCDay() + 6) % 7));
  const out = [];
  for (let i = 0; i < 7; i++) {
    const d = new Date(d0); d.setUTCDate(d0.getUTCDate() + i);
    const iso = d.toISOString().slice(0, 10);
    if (iso > day || iso > baseDay) { out.push({ day: iso, status: iso === day ? "today" : "future" }); continue; }
    if (iso === day) { out.push({ day: iso, status: "today" }); continue; }
    const cal = calCache[iso.slice(0, 7)];
    if (!cal) return null;
    out.push({ day: iso, status: cal.days.find((x) => x.day === iso)?.status || "incomplete" });
  }
  return out;
}

// 今日缺口 + 连续达成两张卡片（规格 3.1、3.2；锁定读服务器 energy.finish，deficit-unify 3.3）
function energyCards(state, t) {
  const en = t.energy, isToday = t.day === state.baseDay;
  const canFinish = isToday && en.complete;  // 今天有饮食记录且没标"没记全"
  const fin = isToday ? en.finish : null;
  const finish = !canFinish ? ""
    : fin ? `<span class="dc-done on">✓ 已点"今天吃完了"${fin.met ? "，已锁定达成" : ""}</span><button class="more" data-undo-finish>撤销</button>`
    : '<button class="dc-done" data-finish-today>今天吃完了</button>';
  const buttons = `<div class="dc-btns"><button class="more" data-goto-food>记录饮食</button>${finish}</div>`
    + (fin ? '<p class="reason">再记、改、删今天的饮食会自动取消，需要重新点</p>' : "");
  const met = todayMet(en);
  const gap = fin && !fin.met ? Math.max(0, (fin.intake_kcal || 0) - (fin.budget_raw_kcal || 0)) : null;
  const streak = en.streak ? streakCard(en.streak, { isToday, met, gap, week: weekOf(t.day, state.baseDay, state.calCache), pop: state.streakPop }) : "";
  return deficitCard(en, { isToday, buttons, id: "d-deficit" }) + streak;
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
  const advice = rec.score == null && rec.reason === "baseline_building"
    ? `<p class="reason">个人基线建立中：已有 ${rec.hrv_nights ?? 0} / 14 晚 HRV。睡觉时戴着手表，满 14 晚后显示恢复分</p>`
    : rec.score == null ? `<p class="reason">${REASON[rec.reason] || "暂无数据"}</p>`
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
    ${showFood && en ? energyCards(state, t) : ""}
  </div>`;
}
