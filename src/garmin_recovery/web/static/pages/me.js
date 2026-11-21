import { esc } from "../util.js";

const sel = (id, opts, cur) => `<select id="${id}" data-setting="${id}">${opts.map(([v, t]) => `<option value="${v}" ${String(cur) === String(v) ? "selected" : ""}>${t}</option>`).join("")}</select>`;
const toggle = (id, on) => `<button class="toggle ${on ? "" : "off"}" data-toggle="${id}" aria-pressed="${on}" aria-label="${id}"></button>`;
const set = (k, sub, right) => `<div class="set"><span class="k">${k}<small>${sub}</small></span>${right}</div>`;

export function render(state, family) {
  const me = state.me, s = me.settings, acc = me.account;
  const status = acc.auth_expired ? '<span class="pill bad">认证失效</span>' : acc.last_sync_error ? '<span class="pill warn">上次同步失败</span>' : acc.last_sync_at ? '<span class="pill good">正常</span>' : '<span class="pill warn">还没同步过</span>';
  return `
  <div class="page-head"><h1>我的</h1><span class="sub">${esc(s.display_name)}</span></div>
  <div class="grid me">
    <section class="card"><h2>Garmin 账号</h2>
      ${set(acc.region === "cn" ? "中国区" : "国际区", `最近同步 ${acc.last_sync_at ? new Date(acc.last_sync_at).toLocaleString() : "—"}${acc.auth_expired ? " · 需要在服务器上重新运行 login" : ""}`, status)}
    </section>
    <section class="card"><h2>显示</h2>
      ${set("界面风格", "清爽：跟随系统浅色/深色；暗夜：始终深色", sel("style", [["clean", "清爽"], ["night", "暗夜"]], s.style))}
      ${set("打开时默认显示", "只影响你自己", sel("default_page", [["today", "今日"], ["trend", "趋势"], ["food", "饮食"], ["sport", "运动"], ["me", "我的"]], s.default_page))}
      ${set("饮食模块", "饮食页、热量环、热量和体重图表", toggle("show_food", s.show_food))}
      ${set("恢复与负荷", "恢复分、HRV、负荷", toggle("show_recovery", s.show_recovery))}
      ${set("基础睡眠需求", "用于计算睡眠需求和睡眠债", sel("base_sleep_hours", [6.5, 7, 7.5, 8, 8.5, 9].map((h) => [h, h + " 小时"]), s.base_sleep_hours))}
    </section>
    ${me.is_admin && family ? `<section class="card"><h2>家庭成员同步状态</h2>
      ${family.map((m) => set(esc(m.display_name), `${m.region === "cn" ? "中国区" : "国际区"} · 最近同步 ${m.last_sync_at ? new Date(m.last_sync_at).toLocaleString() : "—"}`,
        m.auth_expired ? '<span class="pill bad">认证失效</span>' : m.last_sync_error ? '<span class="pill warn">同步失败</span>' : m.last_sync_at ? '<span class="pill good">正常</span>' : '<span class="pill warn">未同步</span>')).join("")}
    </section>` : ""}
    <section class="card"><h2>账号</h2>${set(esc(me.username), "网页登录用户", '<button class="logout" data-logout>退出登录</button>')}</section>
  </div>`;
}
