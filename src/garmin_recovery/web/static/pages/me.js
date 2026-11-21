import { esc } from "../util.js";

const sel = (id, opts, cur) => `<select id="${id}" data-setting="${id}">${opts.map(([v, t]) => `<option value="${v}" ${String(cur) === String(v) ? "selected" : ""}>${t}</option>`).join("")}</select>`;
const toggle = (id, on) => `<button class="toggle ${on ? "" : "off"}" data-toggle="${id}" aria-pressed="${on}" aria-label="${id}"></button>`;
const set = (k, sub, right) => `<div class="set"><span class="k">${k}<small>${sub}</small></span>${right}</div>`;

const fmt = (iso) => {
  if (!iso) return "—";
  const d = new Date(iso), today = new Date();
  const hm = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === today.toDateString()) return `今天 ${hm}`;
  const tm = new Date(today); tm.setDate(today.getDate() + 1);
  if (d.toDateString() === tm.toDateString()) return `明天 ${hm}`;
  return `${d.getMonth() + 1}/${d.getDate()} ${hm}`;
};
const tzName = (tz) => ({ "Asia/Shanghai": "上海时间", UTC: "UTC" }[tz] || tz);

function syncRows(sy) {
  if (!sy) return '<p class="reason">同步状态加载中…</p>';
  const last = sy.last;
  const lastText = !last ? "还没同步过"
    : last.error === "auth_expired" ? `${fmt(last.finished_at)} · Garmin 登录失效`
    : last.error ? `${fmt(last.finished_at)} · 失败（${esc(last.error)}）`
    : last.days_failed ? `${fmt(last.finished_at)} · 成功 ${last.days_ok} 天，<b style="color:var(--warn)">失败 ${last.days_failed} 天</b>`
    : `${fmt(last.finished_at)} · 成功 ${last.days_ok} 天`;
  const btn = sy.running ? '<button class="add" disabled>同步中…</button>'
    : sy.cooldown_until ? `<button class="add" disabled>${fmt(sy.cooldown_until).replace(/^今天 /, "")} 后可再次同步</button>`
    : '<button class="add" data-sync-now>立即同步</button>';
  return `
    <div class="set"><span class="k">自动同步<small>每天 ${sy.schedule.join("、")}（${tzName(sy.timezone)}）</small></span></div>
    <div class="set"><span class="k">最近同步<small>${lastText}</small></span></div>
    <div class="set"><span class="k">下次同步<small>${fmt(sy.next_at)}</small></span>${btn}</div>`;
}

export function render(state, family) {
  const me = state.me, s = me.settings, acc = me.account;
  const status = acc.auth_expired ? '<span class="pill bad">认证失效</span>' : acc.last_sync_error ? '<span class="pill warn">上次同步失败</span>' : acc.last_sync_at ? '<span class="pill good">正常</span>' : '<span class="pill warn">还没同步过</span>';
  return `
  <div class="page-head"><h1>我的</h1><span class="sub">${esc(s.display_name)}</span></div>
  <div class="grid me">
    <section class="card"><h2>Garmin 账号</h2>
      ${set(acc.region === "cn" ? "中国区" : "国际区", acc.auth_expired ? "Garmin 登录已失效，需要重新登录" : "", status)}
      ${syncRows(state.sync)}
    </section>
    <section class="card"><h2>显示</h2>
      ${set("界面风格", "清爽：跟随系统浅色/深色；暗夜：始终深色", sel("style", [["clean", "清爽"], ["night", "暗夜"]], s.style))}
      ${set("打开时默认显示", "只影响你自己", sel("default_page", [["today", "今日"], ["trend", "趋势"], ["food", "饮食"], ["sport", "运动"], ["me", "我的"]], s.default_page))}
      ${set("饮食模块", "饮食页、热量环、热量和体重图表", toggle("show_food", s.show_food))}
      ${set("恢复与负荷", "恢复分、HRV、负荷", toggle("show_recovery", s.show_recovery))}
      ${set("基础睡眠需求", "用于计算睡眠需求和睡眠债", sel("base_sleep_hours", [6.5, 7, 7.5, 8, 8.5, 9].map((h) => [h, h + " 小时"]), s.base_sleep_hours))}
    </section>
    ${s.show_food ? `<section class="card"><h2>减重目标</h2>
      ${set("目标体重", "不填表示只看趋势", `<input id="goalTarget" data-goal type="number" step="0.5" min="20" max="300" value="${state.goal?.target_kg ?? ""}" placeholder="kg" style="width:6em;font:inherit;color:var(--fg);background:var(--surface-2);border:1px solid var(--line);border-radius:8px;padding:4px 8px">`)}
      ${set("每周减重速度", "建议摄入据此计算，不低于安全下限", `<select id="goalRate" data-goal>${[0, 0.25, 0.5, 0.75, 1].map((v) => `<option value="${v}" ${Number(state.goal?.weekly_rate_kg ?? 0.5) === v ? "selected" : ""}>${v} kg</option>`).join("")}</select>`)}
    </section>` : ""}
    ${me.is_admin && family ? `<section class="card"><h2>家庭成员同步状态</h2>
      ${family.map((m) => set(esc(m.display_name), `${m.region === "cn" ? "中国区" : "国际区"} · 最近同步 ${m.last_sync_at ? new Date(m.last_sync_at).toLocaleString() : "—"}`,
        m.auth_expired ? '<span class="pill bad">认证失效</span>' : m.last_sync_error ? '<span class="pill warn">同步失败</span>' : m.last_sync_at ? '<span class="pill good">正常</span>' : '<span class="pill warn">未同步</span>')).join("")}
    </section>` : ""}
    <section class="card"><h2>账号</h2>${set(esc(me.username), "网页登录用户", '<button class="logout" data-logout>退出登录</button>')}</section>
  </div>`;
}
