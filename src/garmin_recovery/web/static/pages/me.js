import { correctionInfo } from "../explain.js";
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

// 错误代码 → 中文提示（服务器只返回固定代码）
export const ERR = {
  invalid_credentials: "账号或密码错误",
  mfa_failed: "验证码错误，请重新输入",
  login_expired: "验证已超时，请重新登录",
  rate_limited: "尝试次数太多，请 10 分钟后再试",
  garmin_unavailable: "暂时连不上 Garmin，请稍后再试",
  different_garmin_user: "这是另一个 Garmin 账号，与原来绑定的不一致，未做修改",
  identity_unverifiable: "无法确认这是原来的 Garmin 账号，请管理员在终端运行 garmin-recovery login 重新登录",
  garmin_user_in_use: "这个 Garmin 账号已经被家里其他成员绑定",
  region_locked: "已经有数据，不能再修改区域",
  not_bound: "还没有绑定 Garmin 账号",
  sync_running: "正在同步，请稍后再试",
  invalid_username: "用户名只能是 3–32 个小写字母、数字或下划线",
  password_too_short: "密码至少 8 个字符",
  invalid_display_name: "显示名称为 1–20 个字",
  username_taken: "用户名已被使用",
};
export const errText = (e) => ERR[e?.message] || `操作失败（${e?.message || e}）`;

const field = (id, label, type = "text", extra = "") => `<label>${label}<input id="${id}" type="${type}" ${extra}></label>`;
const regionName = (r) => (r === "cn" ? "中国区" : "国际区");

function bindForm(g, ui) {
  if (ui.mfaId) return `
    <form class="add-form" id="mfaForm">
      <p class="reason">Garmin 已向你的手机或邮箱发送验证码（5 分钟内有效）</p>
      ${field("mfaCode", "验证码", "text", 'inputmode="numeric" autocomplete="one-time-code" required')}
      <div class="err" data-err="garminErr">${esc(ui.garminErr || "")}</div>
      <button class="primary" type="submit">验证</button>
    </form>`;
  const regionSel = g.has_data
    ? `<p class="reason">区域：${regionName(g.region)}（已有数据，不能修改）</p>`
    : `<label>区域<select id="gRegion">${[["cn", "中国区"], ["global", "国际区"]].map(([v, t]) => `<option value="${v}" ${g.region === v ? "selected" : ""}>${t}</option>`).join("")}</select></label>`;
  return `
    <form class="add-form" id="garminForm">
      ${regionSel}
      ${field("gUser", "Garmin 账号（邮箱或手机号）", "text", 'autocomplete="off" required')}
      ${field("gPass", "Garmin 密码", "password", 'autocomplete="off" required')}
      <p class="reason">密码只用于这一次登录，不会保存；只保存 Garmin 的登录凭证。</p>
      <div class="err" data-err="garminErr">${esc(ui.garminErr || "")}</div>
      <button class="primary" type="submit">登录 Garmin</button>
      ${g.bound ? '<button type="button" class="more" data-garmin-cancel>取消</button>' : ""}
    </form>`;
}

function backfillRows(bf, ui) {
  let line = "";
  if (bf?.running) line = `补拉中：${bf.done_days ?? 0} / ${bf.total_days ?? "?"} 天`;
  else if (bf?.finished_at) line = bf.error ? `上次补拉未完成（${esc(ERR[bf.error] || bf.error)}），可以重新运行，会从中断处继续` : `补拉完成：${bf.done_days} 天`;
  const hint = ui.justBound ? "绑定成功。是否补拉历史数据？" : "补拉历史数据";
  return `
    <div class="set"><span class="k">${hint}<small>${line || "在后台运行，可以离开这个页面"}</small></span>
      <span class="acts"><select id="bfDays" ${bf?.running ? "disabled" : ""}>${[30, 90, 365].map((d) => `<option value="${d}">${d} 天</option>`).join("")}</select>
      <button class="add" data-backfill ${bf?.running ? "disabled" : ""}>${bf?.running ? "补拉中…" : "开始"}</button></span></div>`;
}

// 同步和补拉状态：轮询时只替换这一块，不整页重绘（避免清空正在填写的表单）（Codex PR 26）
export function syncArea(state) {
  return syncRows(state.sync) + backfillRows(state.backfill, state.ui);
}

function garminCard(state) {
  const g = state.garmin, ui = state.ui;
  if (!g) return '<section class="card"><h2>Garmin 账号</h2><p class="reason">加载中…</p></section>';
  if (!g.bound) return `<section class="card" id="garminCard"><h2>Garmin 账号</h2>
      <p class="advice">还没有绑定 Garmin 账号</p>${bindForm(g, ui)}</section>`;
  const status = g.auth_expired ? '<span class="pill bad">登录失效</span>' : '<span class="pill good">已绑定</span>';
  const who = [g.display_name, ...(g.devices || [])].filter(Boolean).map(esc).join(" · ") || "Garmin 账号";
  const test = ui.testMsg ? `<p class="reason">${esc(ui.testMsg)}</p>` : "";
  return `<section class="card" id="garminCard"><h2>Garmin 账号</h2>
      ${set(who, `${regionName(g.region)}${g.auth_expired ? " · Garmin 登录已失效，请重新登录" : ""}`, status)}
      ${test}
      ${ui.garminForm || g.auth_expired ? bindForm(g, ui) : `<div class="set"><span class="k">连接<small>检查 Garmin 登录是否有效</small></span><span class="acts"><button class="add" data-garmin-test ${ui.busy ? "disabled" : ""}>测试连接</button> <button class="add" data-garmin-form>重新登录</button></span></div>`}
      <div id="syncArea">${syncArea(state)}</div>
    </section>`;
}

function familyCard(state) {
  const members = state.members, status = state.family || [], ui = state.ui;
  if (!members) return "";
  const rows = members.map((m, i) => {
    const st = status[i] && status[i].display_name === m.display_name ? status[i] : null;
    const pill = !m.bound ? '<span class="pill warn">未绑定</span>'
      : st?.auth_expired ? '<span class="pill bad">认证失效</span>'
      : st?.last_sync_error ? '<span class="pill warn">同步失败</span>'
      : st?.last_sync_at ? '<span class="pill good">正常</span>' : '<span class="pill warn">未同步</span>';
    const sub = [`@${esc(m.username)}`, m.is_admin ? "管理员" : "", m.bound ? esc(m.garmin_display_name || regionName(m.region)) : "",
      st?.last_sync_at ? `最近同步 ${new Date(st.last_sync_at).toLocaleString()}` : ""].filter(Boolean).join(" · ");
    return set(esc(m.display_name), sub, pill);
  }).join("");
  const form = ui.memberForm ? `
    <form class="add-form" id="memberForm">
      ${field("mName", "显示名称", "text", 'maxlength="20" required')}
      ${field("mUser", "用户名（登录用，小写字母、数字、下划线）", "text", 'autocapitalize="off" autocomplete="off" required')}
      ${field("mPass", "初始密码（至少 8 个字符，告诉对方后请对方自己修改）", "password", 'autocomplete="new-password" required')}
      <div class="err" data-err="memberErr">${esc(ui.memberErr || "")}</div>
      <button class="primary" type="submit">添加</button>
      <button type="button" class="more" data-member-cancel>取消</button>
    </form>` : `<div class="set"><span class="k">${ui.memberMsg ? esc(ui.memberMsg) : "添加家庭成员"}<small>新成员登录后在"我的"页绑定自己的 Garmin 账号</small></span><button class="add" data-member-form>添加成员</button></div>`;
  return `<section class="card"><h2>家庭成员</h2>${rows}${form}</section>`;
}

function accountCard(me, ui) {
  const form = ui.pwForm ? `
    <form class="add-form" id="pwForm">
      ${field("pwCur", "当前密码", "password", 'autocomplete="current-password" required')}
      ${field("pwNew", "新密码（至少 8 个字符）", "password", 'autocomplete="new-password" required')}
      ${field("pwNew2", "再输一次新密码", "password", 'autocomplete="new-password" required')}
      <div class="err" data-err="pwErr">${esc(ui.pwErr || "")}</div>
      <button class="primary" type="submit">修改密码</button>
      <button type="button" class="more" data-pw-cancel>取消</button>
    </form>` : `<div class="set"><span class="k">登录密码<small>${ui.pwMsg ? esc(ui.pwMsg) : "修改后，其他设备上的登录会失效"}</small></span><button class="add" data-pw-form>修改密码</button></div>`;
  return `<section class="card"><h2>账号</h2>${set(esc(me.username), "网页登录用户", '<button class="logout" data-logout>退出登录</button>')}${form}</section>`;
}

export function render(state) {
  const me = state.me, s = me.settings, ui = state.ui;
  return `
  <div class="page-head"><h1>我的</h1><span class="sub">${esc(s.display_name)}</span></div>
  <div class="grid me">
    ${garminCard(state)}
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
      ${set("运动消耗吃回比例", "比平时多运动消耗的热量，允许吃回的比例", `<select id="goalEatBack" data-goal>${[0, 25, 50, 75, 100].map((v) => `<option value="${v}" ${Number(state.goal?.eat_back_pct ?? 50) === v ? "selected" : ""}>${v}%</option>`).join("")}</select>`)}
      ${correctionRow(state)}
    </section>` : ""}
    ${me.is_admin ? familyCard(state) : ""}
    ${accountCard(me, ui)}
    <section class="card"><h2>帮助</h2>${set("算法说明", "恢复、负荷、睡眠、缺口、预计天数是怎么算的", '<a class="add" href="/algorithms.html" target="_blank" rel="noopener">查看</a>')}</section>
  </div>`;
}

// 「手表校正」一行（energy-simple 5）：本周的校正系数一句话 + ⓘ（四行算式）；数据来自 /api/today 的 energy.correction
function correctionRow(state) {
  const cor = state.todayCache?.[state.baseDay]?.energy?.correction;
  if (!cor) return "";
  return `<div class="set"><span class="k">手表校正 ${correctionInfo(cor)}<small>${esc(cor.sentence)}</small></span><span class="num">${cor.reason ? "未启用" : "× " + cor.c.toFixed(2)}</span></div>`;
}

// 今日、趋势、运动页：还没绑定 Garmin 时显示
export function unbound() {
  return `<div class="empty"><p class="advice">还没有绑定 Garmin 账号</p><p class="reason">绑定后会自动同步恢复、睡眠、负荷和运动数据。饮食页可以正常使用。</p><button class="add" data-page="me">去绑定</button></div>`;
}
