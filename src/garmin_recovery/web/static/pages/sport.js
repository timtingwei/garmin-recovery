import { css } from "../charts.js";
import { esc, localTime, typeName } from "../util.js";

const f1 = (v) => (v == null ? "—" : (Math.round(v * 10) / 10).toFixed(1));

function detail(a) {
  if (!a) return '<div class="detail-empty">选择一条运动查看详情</div>';
  const lt = localTime(a.start_utc), [name] = typeName(a.type);
  const names = ["热身", "轻松", "有氧", "乳酸阈", "最大"], cols = ["#8fb3c4", "#4f9bb8", css("--good"), css("--warn"), css("--bad")];
  const tot = a.hr_zones.reduce((s, z) => s + (z.seconds || 0), 0) || 1;
  const kv = [["时长", Math.round((a.duration_s || 0) / 60) + " 分钟"], ["距离", a.distance_m != null ? (a.distance_m / 1000).toFixed(2) + " km" : "—"], ["消耗", (a.kcal ?? "—") + " kcal"],
    ["平均心率", (a.avg_hr ?? "—") + " bpm"], ["最大心率", (a.max_hr ?? "—") + " bpm"], ["训练效果", `有氧 ${f1(a.aerobic_te)} · 无氧 ${f1(a.anaerobic_te)}`]];
  return `
    <button class="back" data-back>← 返回列表</button>
    <div class="row"><div><div style="font-size:20px;font-weight:700">${name}</div><div class="act-meta">${lt.d.getFullYear()}年${lt.md.replace("/", "月")}日 周${lt.wk} ${lt.hm}</div></div>${a.strain != null ? `<span class="pill good">当天负荷贡献 +${a.strain}</span>` : ""}</div>
    <div class="kv" style="margin-top:14px">${kv.map(([k, v]) => `<div class="stat"><div class="k">${k}</div><div class="v" style="font-size:17px">${v}</div></div>`).join("")}</div>
    <h2 style="margin-top:18px">心率区间</h2>
    ${a.hr_zones.length ? a.hr_zones.map((z) => `<div class="zone"><span>${z.zone} ${names[z.zone - 1] || ""}</span><div class="meter"><i style="width:${(z.seconds || 0) / tot * 100}%;background:${cols[z.zone - 1] || css("--accent")}"></i></div><span class="num" style="text-align:right">${Math.round((z.seconds || 0) / 60)} 分</span></div>`).join("") : '<p class="reason">这次运动没有心率区间数据</p>'}`;
}

export function render(state) {
  const s = state.sport;
  let html = "", mon = "";
  s.items.forEach((a) => {
    const lt = localTime(a.start_utc), [name, ico] = typeName(a.type);
    const m = `${lt.d.getFullYear()}年${lt.d.getMonth() + 1}月`;
    if (m !== mon) { html += `<div class="month">${m}</div>`; mon = m; }
    html += `<button class="act-row" data-act="${esc(a.id)}" ${s.selected?.id === a.id ? 'aria-current="true"' : ""}>
      <span class="act-ico">${ico}</span>
      <span><b>${name}</b><br><span class="act-meta">${lt.md} 周${lt.wk} · ${Math.round((a.duration_s || 0) / 60)} 分钟</span></span>
      <span class="act-r"><span class="num">${a.kcal ?? "—"}</span> kcal<br><span class="act-meta">♥ ${a.avg_hr ?? "—"}</span></span></button>`;
  });
  if (!s.items.length) html = '<div class="empty">还没有运动记录</div>';
  if (s.more) html += '<button class="more" data-more>加载更多</button>';
  return `
  <div class="page-head"><h1>运动</h1></div>
  <div class="split ${s.selected ? "showing-detail" : ""}">
    <section class="card list-card">${html}</section>
    <section class="card detail-card">${detail(s.selected)}</section>
  </div>`;
}
