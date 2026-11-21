import { css } from "../charts.js";
import { REASON, ZONE_CLASS, ZONE_TEXT, esc, hm, localTime, ring, typeName } from "../util.js";

export function render(state, t) {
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
    const pct = en?.ratio == null ? null : Math.round(en.ratio * 100);
    rings.push(item("kcal", ring(en?.ratio == null ? null : en.ratio, 1, css(en?.status === "over" ? "--bad" : "--good"), pct == null ? "—" : `${pct}<small>%</small>`), "热量"));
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
    ${showFood && en ? `<section class="card" id="d-kcal"><h2>今日热量</h2>
      <div><span class="big">${Math.round(en.intake_kcal).toLocaleString()}</span> <span class="sub">/ ${en.suggested_kcal == null ? "—" : en.suggested_kcal.toLocaleString()} kcal 已吃</span></div>
      ${en.suggested_kcal != null ? `<span class="pill ${en.status === "over" ? "bad" : "good"}">${en.status === "over" ? "超出 " + Math.round(-en.remaining_kcal) : "还可以吃 " + Math.round(en.remaining_kcal)} kcal</span>` : ""}
      <div class="metrics">
        <div class="metric"><span class="k">消耗</span><span class="v">${en.burn_kcal == null ? "—" : en.burn_kcal.toLocaleString()} <small>kcal</small></span><span class="act-meta">${t.day === state.baseDay ? "截至目前" : "Garmin 估算"}</span></div>
        <div class="metric"><span class="k">热量缺口</span><span class="v">${en.deficit_kcal == null ? "—" : Math.round(en.deficit_kcal)} <small>kcal</small></span><span class="act-meta">${!en.complete ? "记录完整后计算" : t.day === state.baseDay ? "截至目前" : ""}</span></div>
      </div>
      ${en.floor_applied ? '<p class="reason">目标减重速度过快，已按安全下限给出建议</p>' : ""}
      <button class="more" data-goto-food>记录饮食</button></section>` : ""}
  </div>`;
}
