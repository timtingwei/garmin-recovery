import { AuthError, api } from "./api.js";
import { esc, localTime } from "./util.js";
import * as food from "./pages/food.js";
import * as me from "./pages/me.js";
import * as photo from "./pages/photo.js";
import * as sport from "./pages/sport.js";
import * as today from "./pages/today.js";
import * as trend from "./pages/trend.js";
import { confetti, lateCelebration, markCelebrated, needLateCelebration } from "./streak.js";

const $ = (s) => document.querySelector(s);
const ICONS = {
  today: '<path d="M12 3a9 9 0 1 0 9 9" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><circle cx="12" cy="12" r="3.2" fill="currentColor"/>',
  trend: '<path d="M3 17l5-6 4 3 7-9" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
  food: '<path d="M7 3v8M5 3v5a2 2 0 0 0 4 0V3M7 11v10M16 3c-2 2-2 7 0 9v9" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
  sport: '<circle cx="14" cy="4.5" r="2" fill="currentColor"/><path d="M6 21l4-6 3 2v4M8 11l3-3 3 3 3 1M11 8l-1 5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
  me: '<circle cx="12" cy="8" r="4" fill="none" stroke="currentColor" stroke-width="2"/><path d="M4 21c1-4 4.5-6 8-6s7 2 8 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
};
const PAGES = [["today", "今日"], ["trend", "趋势"], ["food", "饮食"], ["sport", "运动"], ["me", "我的"]];
const freshData = () => ({
  todayCache: {}, todayDay: null, baseDay: null,
  calCache: {}, streakPop: false,  // 缺口月历按月缓存（今日页本周达成点、趋势页月历共用）
  trend: { chart: "recovery", range: 30, data: {}, month: null, nowMonth: null, calSel: null },
  sport: { items: [], more: false, selected: null, loaded: false },
  family: null,
  food: { day: null, cache: {}, meal: food.defaultMeal(), weightInfo: "", editing: null, editMeal: null, editDraft: null, manual: false, photo: null },
  vision: null,
  goal: null,
  correction: null,  // 本周的手表校正（energy.correction），和数据缓存分开存：清缓存不影响「我的」页这一行（Codex PR 65）
  sync: null,
  garmin: null, backfill: null, members: null,
  ui: { garminForm: false, mfaId: null, busy: false, garminErr: "", testMsg: "", justBound: false,
        memberForm: false, memberErr: "", memberMsg: "", pwForm: false, pwErr: "", pwMsg: "" },
});
const NEEDS_GARMIN = ["today", "trend", "sport"];
const unboundHere = () => NEEDS_GARMIN.includes(state.page) && state.garmin && !state.garmin.bound;
const state = { me: null, page: "today", gen: 0, ...freshData() };
// 登录、退出、会话失效时调用：清空上一个人的全部数据，并让还没返回的请求作废
function resetAccountState() {
  Object.assign(state, freshData());
  state.gen += 1;
}
class Stale extends Error {}
// 换了用户后，旧请求的结果和错误都作废（Codex PR 36：拒绝时也要检查，否则旧会话的 401 会把新用户踢出）
const fresh = async (gen, promise) => {
  let v;
  try { v = await promise; } catch (e) { if (gen !== state.gen) throw new Stale(); throw e; }
  if (gen !== state.gen) throw new Stale();
  return v;
};
const wide = () => matchMedia("(min-width: 900px)").matches;

function applyStyle() {
  if (state.me?.settings.style === "night") document.documentElement.setAttribute("data-style", "night");
  else document.documentElement.removeAttribute("data-style");
}
function visiblePages() {
  return PAGES.filter(([k]) => state.me.settings.show_food || k !== "food");
}
function nav() {
  const pages = visiblePages();
  const html = pages.map(([k, t]) => `<button class="tab" data-page="${k}" ${state.page === k ? 'aria-current="page"' : ""}><svg viewBox="0 0 24 24" aria-hidden="true">${ICONS[k]}</svg>${t}</button>`).join("");
  $("#tabbar").innerHTML = html; $("#sideTabs").innerHTML = html;
  $("#tabbar").style.gridTemplateColumns = `repeat(${pages.length}, 1fr)`;
  $("#who").textContent = state.me.settings.display_name;
}
function showError(e) {
  $("#main").innerHTML = `<div class="empty">加载失败：${esc(e.message || e)}<br><button class="more" data-retry>重试</button></div>`;
}

function loginView(msg = "") {
  $("#tabbar").innerHTML = ""; $("#sideTabs").innerHTML = ""; $("#who").textContent = "";
  document.documentElement.removeAttribute("data-style");
  $("#main").innerHTML = `
    <form class="login" id="loginForm">
      <h1>恢复看板</h1>
      <label>用户名<input id="username" autocomplete="username" required></label>
      <label>密码<input id="password" type="password" autocomplete="current-password" required></label>
      <div class="err" id="loginErr">${msg}</div>
      <button type="submit">登录</button>
    </form>`;
  $("#loginForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const me = await api.login($("#username").value.trim(), $("#password").value);
      resetAccountState();
      state.me = me;
      state.page = me.settings.default_page;  // 刚登录：打开这个人自己的默认页，不沿用上一个人地址栏里的页面
      start();
    } catch (err) {
      $("#loginErr").textContent = err.status === 401 ? "用户名或密码错误（连续输错 5 次会锁定 15 分钟）" : "登录失败：" + err.message;
    }
  });
}

async function load() {
  const p = state.page, gen = state.gen;
  if (!state.garmin || p === "me") state.garmin = await fresh(gen, api.garmin());
  if (unboundHere()) return;  // 还没绑定：不加载健康数据，显示"去绑定"
  if (p === "today") {
    if (!state.baseDay) {
      const t = await fresh(gen, api.today());
      state.baseDay = t.day; state.todayCache[t.day] = t;
      if (!state.todayDay) state.todayDay = t.day;
    }
    if (!state.todayCache[state.todayDay]) state.todayCache[state.todayDay] = await fresh(gen, api.today(state.todayDay));
    const tt = state.todayCache[state.baseDay];
    if (tt?.energy?.correction) state.correction = tt.energy.correction;
    await loadWeek(gen, state.todayCache[state.todayDay]);
  }
  if (p === "trend" && state.trend.chart === "deficit") {
    const tr = state.trend;
    if (!tr.nowMonth) {  // 第一次打开：不带 month，由服务器按账号时区给出本月
      const cal = await fresh(gen, api.deficitCalendar());
      state.calCache[cal.month] = cal; tr.nowMonth = cal.month;
      if (!tr.month) tr.month = cal.month;
    }
    if (!state.calCache[tr.month]) state.calCache[tr.month] = await fresh(gen, api.deficitCalendar(tr.month));
  } else if (p === "trend") {
    const { chart, range, data } = state.trend, key = `${chart}:${range}`;
    if (!data[key]) data[key] = await fresh(gen, api.trends(chart, range));
  }
  if (p === "sport" && !state.sport.loaded) await loadActivities(true);
  if (p === "me" && state.me.is_admin) {
    [state.family, state.members] = await fresh(gen, Promise.all([api.family(), api.members()]));
  }
  if ((p === "me" || p === "food") && !state.goal) state.goal = await fresh(gen, api.goal());
  if (p === "me" && state.garmin.bound) {
    const [sy, bf] = await fresh(gen, Promise.all([api.syncStatus(), api.backfillStatus()]));
    setSyncStatus(sy, bf);
    scheduleSyncRefresh();
  }
  // 数据缓存失效（同步、补拉、改饮食）后重新取；取到之前先显示旧值（Codex PR 65）
  if (p === "me" && state.me.settings.show_food && state.garmin.bound && (!state.correction || !state.todayCache[state.baseDay])) {
    // 「手表校正」一行用今天的 energy.correction（energy-simple 5）。
    // 放在 setSyncStatus 之后：它可能清掉数据缓存（Codex PR 65）
    const t = await fresh(gen, api.today());
    state.baseDay = t.day; state.todayCache[t.day] = t;
    if (!state.todayDay) state.todayDay = t.day;  // 今日页按 todayDay 取缓存（Codex PR 65）
    state.correction = t.energy?.correction ?? null;
  }
  if (p === "food" && !state.vision) state.vision = await fresh(gen, api.vision());
  if (p === "food") {
    if (!state.baseDay) {
      const t = await fresh(gen, api.today());
      state.baseDay = t.day; state.todayCache[t.day] = t;
      if (!state.todayDay) state.todayDay = t.day;
    }
    const d = state.food.day || state.baseDay;
    state.food.day = d;
    if (!state.food.cache[d]) state.food.cache[d] = await fresh(gen, api.food(d));
    if (!state.food.weights) state.food.weights = (await fresh(gen, api.weights(14))).items;
  }
}
// 连续达成卡片的"本周一到周日"：加载这一周涉及的月份（最多两个月）。失败不影响页面，只是不显示这一行
async function loadWeek(gen, t) {
  if (!t?.energy?.streak || !state.me.settings.show_food) return;
  const d0 = new Date(t.day + "T00:00:00Z");
  d0.setUTCDate(d0.getUTCDate() - ((d0.getUTCDay() + 6) % 7));
  const months = new Set([d0.toISOString().slice(0, 7), t.day.slice(0, 7)]);
  try {
    for (const m of months) if (!state.calCache[m]) state.calCache[m] = await fresh(gen, api.deficitCalendar(m));
  } catch (e) { if (e instanceof Stale || e instanceof AuthError) throw e; }
}
// 迟到的庆祝（规格 3.2）：今天第一次打开今日页、昨天达成、本设备还没为昨天庆祝过
function maybeLateCelebration() {
  const t = state.todayCache[state.todayDay];
  if (state.page !== "today" || !t || t.day !== state.baseDay || !state.me.settings.show_food) return;
  const yesterday = shiftDay(t.day, 1), user = state.me.username;
  if (!needLateCelebration(user, yesterday, t.energy?.streak)) return;
  markCelebrated(user, yesterday);
  lateCelebration(t.energy.streak.current);
}
async function loadActivities(reset) {
  const gen = state.gen, s = state.sport, before = reset ? null : s.items.at(-1)?.start_utc;
  const { items } = await fresh(gen, api.activities(before, 30));
  s.items = reset ? items : s.items.concat(items);
  s.more = items.length === 30; s.loaded = true;
  if (reset && wide() && items.length && !s.selected) s.selected = await fresh(gen, api.activity(items[0].id));
}
// 今日页的日期：0 = 今天，1 = 昨日，2 = 前日（按账号时区，以服务器返回的"今天"为准）
function shiftDay(iso, back) {
  const d = new Date(iso + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() - back);
  return d.toISOString().slice(0, 10);
}

function render() {
  nav();
  const p = state.page;
  const loading = '<div class="loading">加载中…</div>';
  const t = state.todayCache[state.todayDay];
  const html = p === "food" && state.food.photo ? photo.render(state)
    : unboundHere() ? me.unbound()
    : NEEDS_GARMIN.includes(p) && !state.garmin ? loading
    : p === "today" ? (t ? today.render(state, t) : loading)
    : p === "sport" && !state.sport.loaded ? loading
    : p === "trend" ? trend.render(state, state.trend.chart === "deficit" ? state.calCache[state.trend.month] : state.trend.data[`${state.trend.chart}:${state.trend.range}`])
    : p === "food" ? (state.food.cache[state.food.day] ? food.render(state, state.food.cache[state.food.day]) : loading)
    : p === "sport" ? sport.render(state)
    : me.render(state);
  $("#main").innerHTML = html;
  state.streakPop = false;
}

async function go(page) {
  tipEl().hidden = true;
  if (!PAGES.some(([k]) => k === page)) page = state.me.settings.default_page;
  if (page !== "food") state.food.photo = null;  // 离开饮食页即丢弃照片和识别结果
  state.page = page;
  try { history.replaceState(null, "", "#" + page); } catch (_) {}
  render();
  // 加载期间用户已切到别的页面：不重绘（那一页由它自己的 go 负责）
  try { await load(); if (state.page === page) { render(); maybeLateCelebration(); maybeAlgoNotice(); } } catch (e) { handle(e); }
}
function handle(e) {
  if (e instanceof Stale) return;  // 换了用户，丢弃旧请求的结果
  if (e instanceof AuthError) { resetAccountState(); state.me = null; loginView("登录已过期，请重新登录"); }
  else showError(e);
}

// 保存同步/补拉状态。补拉完成时间变了（不管是否一直停在"我的"页看着它完成）就清空健康数据缓存（Codex PR 26）
function setSyncStatus(sy, bf) {
  const prev = state.backfill;
  state.sync = sy; state.backfill = bf;
  if (bf?.finished_at && bf.finished_at !== prev?.finished_at) clearDataCaches();
}

// 只刷新"我的"页的同步/补拉区域；不在"我的"页时什么也不做
function renderSyncArea() {
  const el = $("#syncArea");
  if (state.page === "me" && el) el.innerHTML = me.syncArea(state);
}

// 同步状态自动刷新（Codex PR 24）：同步中每 5 秒查一次；冷却中到期时刷新，让按钮恢复可点
let syncTimer = null;
function scheduleSyncRefresh() {
  clearTimeout(syncTimer);
  const sy = state.sync;
  if (!sy || state.page !== "me") return;
  let wait = null;
  if (sy.running || state.backfill?.running) wait = 5000;
  else if (sy.cooldown_until) wait = Math.max(1000, new Date(sy.cooldown_until) - Date.now() + 1000);
  if (wait == null) return;
  const gen = state.gen;
  syncTimer = setTimeout(async () => {
    if (state.page !== "me" || gen !== state.gen) return;
    try {
      const [sy, bf] = await fresh(gen, Promise.all([api.syncStatus(), api.backfillStatus()]));
      setSyncStatus(sy, bf);
    } catch (e) { return handle(e); }
    // 响应回来前已经切到别的页面：不动它（缓存被清空时 clearDataCaches 已安排重新加载）
    if (state.page !== "me") return;
    renderSyncArea(); scheduleSyncRefresh();
  }, wait);
}

// 立即同步：启动后每 3 秒查一次状态，完成后清空数据缓存并刷新
async function syncNow() {
  const gen = state.gen;
  try { await api.syncNow(); } catch (e) { if (!(e.status === 409 || e.status === 429)) return handle(e); }
  for (;;) {
    let sy;
    try { sy = await fresh(gen, api.syncStatus()); } catch (e) { return handle(e); }
    state.sync = sy;
    if (state.page === "me") renderSyncArea();
    if (!sy.running) break;
    await new Promise((r) => setTimeout(r, 3000));
    if (gen !== state.gen) return;
  }
  // 当前在其他页面时由 clearDataCaches 重新加载（Codex PR 24/26）；"我的"页只刷新同步区域，保留正在填写的表单
  clearDataCaches();
  renderSyncArea();
  scheduleSyncRefresh();  // 冷却到期时让按钮恢复可点（Codex PR 26）
}

// 数据有变化（同步、补拉、绑定）：清空健康数据缓存，下次打开页面时重新加载
// 当前停在健康数据页面时立即重新加载它（不管是哪条异步路径清空的缓存，都不会停在"加载中"）（Codex PR 26）
// 饮食页的所有缓存（各天饮食、最近称重）一起失效：同步、补拉、改饮食、改称重都走这里（Codex PR 56）
function clearFoodCaches() { state.food.cache = {}; state.food.weights = null; }
function clearDataCaches() {
  Object.assign(state, { todayCache: {}, baseDay: null, todayDay: null, calCache: {} }); state.trend.data = {};
  // 月历的"本月"也随日期基准失效（页面跨月开着，同步后要能切到新的本月，Codex PR 47）
  Object.assign(state.trend, { month: null, nowMonth: null, calSel: null });
  state.sport = { items: [], more: false, selected: null, loaded: false };
  clearFoodCaches();
  if (state.me && state.page !== "me") { const gen = state.gen; setTimeout(() => { if (gen === state.gen && state.page !== "me") go(state.page); }); }
}

// ---------------------------------------------------------------- Garmin 绑定、家庭成员、改密码（PR B）
const ui = () => state.ui;
// 表单提交：提交期间按钮禁用；出错时只更新表单里的错误提示（不重新渲染，保留已填内容）
async function uiAction(fn, errKey, form) {
  const gen = state.gen, btn = form?.querySelector("button[type=submit]"), label = btn?.textContent;
  if (btn) { btn.disabled = true; btn.textContent = "请稍候…"; }
  // fn(gen)：每个异步结果都用 fresh(gen, …) 包一层，换了用户就丢弃，不写进新用户的状态（Codex PR 26）
  try { await fn(gen); }
  catch (e) {
    if (e instanceof AuthError || e instanceof Stale) return handle(e);
    if (gen !== state.gen) return;
    ui()[errKey] = me.errText(e);
    const el = document.querySelector(`[data-err="${errKey}"]`);
    if (el && el.isConnected && !e.rerender) {
      el.textContent = ui()[errKey];
      if (btn) { btn.disabled = false; btn.textContent = label; }
      return;
    }
  }
  if (gen !== state.gen) return;
  ui().busy = false;
  if (state.page === "me") render();
}
async function bindDone(res) {
  Object.assign(ui(), { garminForm: false, mfaId: null, garminErr: "", justBound: true,
    testMsg: `已连接：${[res.display_name, ...(res.devices || [])].filter(Boolean).join(" · ") || "Garmin 账号"}` });
  clearDataCaches();
  await go("me");
}
function garminLogin(form) {
  const body = { username: $("#gUser").value.trim(), password: $("#gPass").value };
  const region = $("#gRegion")?.value;
  if (region) body.region = region;
  ui().garminErr = "";
  return uiAction(async (gen) => {
    const res = await fresh(gen, api.garminLogin(body));
    if (res.status === "mfa_required") { ui().mfaId = res.login_id; return; }
    await bindDone(res);
  }, "garminErr", form);
}
function garminMfa(form) {
  const code = $("#mfaCode").value.trim();
  ui().garminErr = "";
  return uiAction(async (gen) => {
    try { await bindDone(await fresh(gen, api.garminMfa(ui().mfaId, code))); }
    catch (e) { if (e.message === "login_expired") { ui().mfaId = null; e.rerender = true; } throw e; }
  }, "garminErr", form);
}
function garminTest() {
  ui().busy = true; ui().testMsg = "正在连接 Garmin…"; render();
  return uiAction(async (gen) => {
    const res = await fresh(gen, api.garminTest());
    ui().testMsg = res.ok ? `连接正常：${[res.display_name, ...(res.devices || [])].filter(Boolean).join(" · ")}` : "Garmin 登录已失效，请重新登录";
    state.garmin = await fresh(gen, api.garmin());
  }, "testMsg");
}
function startBackfill() {
  const days = +$("#bfDays").value;
  return uiAction(async (gen) => {
    setSyncStatus(state.sync, await fresh(gen, api.backfill(days)));
    ui().justBound = false;
    scheduleSyncRefresh();
  }, "testMsg");
}
function addMember(form) {
  const body = { display_name: $("#mName").value, username: $("#mUser").value.trim(), password: $("#mPass").value };
  return uiAction(async (gen) => {
    const m = await fresh(gen, api.addMember(body));
    Object.assign(ui(), { memberForm: false, memberErr: "", memberMsg: `已添加 ${m.display_name}（用户名 ${m.username}）` });
    await go("me");
  }, "memberErr", form);
}
function changePassword(form) {
  const cur = $("#pwCur").value, n1 = $("#pwNew").value, n2 = $("#pwNew2").value;
  if (n1 !== n2) { $('[data-err="pwErr"]').textContent = "两次输入的新密码不一致"; return; }
  return uiAction(async (gen) => {
    await fresh(gen, api.changePassword(cur, n1));
    Object.assign(ui(), { pwForm: false, pwErr: "", pwMsg: "密码已修改，其他设备需要重新登录" });
  }, "pwErr", form);
}

// 读取"记录一餐"表单里选择的份数；自定义时弹窗输入。非法时提示并返回 null
function readServings() {
  let v = $("#logServings")?.value ?? "1";
  if (v === "custom") v = prompt("份数（0.1–10）", "1") ?? "1";
  const n = parseFloat(v);
  if (!(n >= 0.1 && n <= 10)) { foodErr("份数要在 0.1 到 10 之间"); return null; }
  return n;
}
// 把某一餐已记录的食物存为常用组合：默认名"<餐别> A/B/C…"，可改名（1–20 字）
function saveCombo(meal) {
  const data = state.food.cache[state.food.day];
  const logs = data.logs.filter((x) => x.meal === meal);
  if (!logs.length) return;
  // 不满足组合限制时明确提示，不截断、不改热量（Codex PR 34）
  if (logs.length > 20) { alert("一个组合最多 20 样食物，这一餐有 " + logs.length + " 样，不能存为组合"); return; }
  const big = logs.find((x) => x.kcal > 5000);
  if (big) { alert(`"${big.name}" 超过 5000 kcal，不能存进组合`); return; }
  const base = food.MEAL_NAMES[meal], used = new Set((data.combos || []).map((c) => c.name));
  const letter = [..."ABCDEFGHIJKLMNOPQRSTUVWXYZ"].find((l) => !used.has(`${base} ${l}`)) || "";
  const name = (prompt("组合名称（1–20 个字）", `${base} ${letter}`) ?? "").trim();
  if (!name) return;
  if (name.length > 20) { alert("名称最多 20 个字"); return; }
  return foodAction(() => api.addCombo({ name, items: logs.map((x) => ({ name: x.name, kcal: x.kcal })) }));
}

// ---------------------------------------------------------------- 拍照识别（food-photo PR B）
function photoClick(t) {
  const d = t.dataset;
  if (t.hasAttribute("data-photo-start")) { state.food.photo = photo.newFlow(); window.scrollTo(0, 0); return render(); }
  const flow = state.food.photo;
  if (!flow) return;
  if (t.hasAttribute("data-photo-close")) { state.food.photo = null; return render(); }
  // 保存中、或已有条目保存成功后，结果不能再被替换或修改（Codex PR 36）：已保存的条目锁定
  const locked = flow.saving || flow.items.some((it) => it.saved);
  if (d.photoDel != null) { flow.images.splice(+d.photoDel, 1); return render(); }
  if (t.hasAttribute("data-photo-back")) { if (locked) return; flow.step = "capture"; flow.err = ""; return render(); }
  if (t.hasAttribute("data-photo-go")) return recognizePhotos();
  if (d.photoSize || d.photoShare) {
    const [i, v] = (d.photoSize || d.photoShare).split(":");
    if (flow.saving || flow.items[+i].saved || flow.items[+i].manualKcal != null) return;  // 手动改过热量后份量按钮不再生效（规格 B1）
    flow.items[+i][d.photoSize ? "size" : "share"] = +v;
    return render();
  }
  if (flow.saving) return;  // 保存过程中不允许再改
  if (d.photoRemove != null) { if (flow.items[+d.photoRemove].saved) return; flow.items.splice(+d.photoRemove, 1); return render(); }
  if (t.hasAttribute("data-photo-add")) { if (locked) return; flow.items.push(photo.blankItem()); return render(); }
  if (t.hasAttribute("data-photo-save")) return savePhotoItems();
}

async function addPhotoFiles(input) {
  const flow = state.food.photo;
  const files = [...input.files].slice(0, photo.MAX_PHOTOS - flow.images.length);
  for (const f of files) {
    try { flow.images.push(await photo.compress(f)); } catch (_) { flow.err = photo.PHOTO_ERR.invalid_image; }
  }
  render();
}

async function recognizePhotos() {
  const flow = state.food.photo, gen = state.gen;
  flow.step = "loading"; flow.err = ""; flow.slow = false; render();
  const slowTimer = setTimeout(() => { if (state.food.photo === flow && flow.step === "loading") { flow.slow = true; render(); } }, 15000);
  try {
    const res = await fresh(gen, api.recognize({ images: flow.images.map((u) => u.split(",")[1]), hint: flow.hint.trim() || null, meal: state.food.meal }));
    if (state.food.photo !== flow) return;  // 已经关闭或重新开始
    flow.items = res.items.map(photo.toItem); flow.step = "result";
  } catch (e) {
    if (e instanceof Stale || state.food.photo !== flow) return;  // 换了用户或已关闭这次拍照：丢弃
    if (e instanceof AuthError) return handle(e);
    flow.step = "capture"; flow.err = photo.PHOTO_ERR[e.message] || "识别失败：" + e.message;
  } finally { clearTimeout(slowTimer); }
  if (state.page === "food") render();
}

async function savePhotoItems() {
  const flow = state.food.photo, gen = state.gen, day = state.food.day, meal = state.food.meal;
  if (flow.saving) return;  // 防止连续点击重复保存（Codex PR 36）
  const items = flow.items.map((it) => ({ name: photo.logName(it).trim(), kcal: photo.itemKcal(it) }));
  if (items.some((x) => !x.name)) { flow.err = "每一样都要有名字"; return render(); }
  if (items.some((x) => !(x.kcal >= 0 && x.kcal <= 5000))) { flow.err = "热量要在 0–5000 之间"; return render(); }
  const alive = () => state.food.photo === flow && gen === state.gen;
  const snapshot = flow.items;  // 保存期间结果数组不会被替换（重拍已禁用），这里再保险用快照
  flow.saving = true; flow.err = ""; render();
  try {
    // 已保存成功的项记下来，失败后重试时跳过，不会重复记录
    for (const [i, x] of items.entries()) {
      if (snapshot[i].saved) continue;
      await fresh(gen, api.addLog({ day, meal, name: x.name, kcal: x.kcal }));
      snapshot[i].saved = true;
    }
    if (flow.saveCombo) {
      const base = food.MEAL_NAMES[meal], used = new Set((state.food.cache[day]?.combos || []).map((c) => c.name));
      const letter = [..."ABCDEFGHIJKLMNOPQRSTUVWXYZ"].find((l) => !used.has(`${base} ${l}`)) || "";
      try { await fresh(gen, api.addCombo({ name: `${base} ${letter}`.trim(), items: items.slice(0, 20) })); }
      catch (e) { if (e instanceof Stale) throw e; alert("饮食已记录，但组合没有保存：" + (FOOD_ERR[e.message] || e.message)); }
    }
  } catch (e) {
    flow.saving = false;
    if (e instanceof Stale) return;
    if (e instanceof AuthError) return alive() ? handle(e) : undefined;
    foodChanged(day);  // 前面几样可能已经记上了
    if (!alive()) return;
    const n = flow.items.filter((it) => it.saved).length;
    flow.err = (n ? `已记录 ${n} 样，` : "") + (FOOD_ERR[e.message] || "保存失败：" + e.message) + (n ? "，再点一次只保存剩下的" : "");
    return render();
  }
  flow.saving = false;
  foodChanged(day);
  if (!alive()) return;  // 保存期间已离开或重新开始拍照：不打断当前页面
  state.food.photo = null; await go("food");
}

// "今天吃完了"（deficit-unify 3.1、3.3）：服务器按点击时的已吃和额度判定并锁定，之后不再改判。
// 锁定为达成：天数 +1 并撒花
let finishing = false;  // 防止连点
// 请求返回时用户可能已经切到别的页面（饮食页、缺口月历……）：它们的缓存刚被清掉，
// 只重绘会停在"加载中…"，所以不在今日页时一律重新加载当前页（Codex PR 65）
function afterFinish() {
  if (state.page === "today") render(); else go(state.page);
}
async function finishToday() {
  const t = state.todayCache[state.todayDay];
  if (!t || t.day !== state.baseDay || finishing) return;
  const gen = state.gen, user = state.me.username;
  finishing = true;
  try {
    const fin = await fresh(gen, api.finishToday());
    t.energy.finish = fin; state.calCache = {}; delete state.food.cache[t.day];  // 饮食页共用缺口卡片（Codex PR 65）
    if (fin?.met) { markCelebrated(user, t.day); state.streakPop = true; }
    afterFinish();
    if (fin?.met) confetti();
  } catch (e) { handle(e); } finally { finishing = false; }
}
async function undoFinish() {
  const t = state.todayCache[state.todayDay];
  if (!t || t.day !== state.baseDay || finishing) return;
  const gen = state.gen;
  finishing = true;
  try {
    await fresh(gen, api.unfinishToday());
    t.energy.finish = null; state.calCache = {}; delete state.food.cache[t.day];
    afterFinish();
  } catch (e) { handle(e); } finally { finishing = false; }
}
// 上线后第一次打开今日页提示一次算法更新（energy-simple 6），记在本设备
const ALGO_KEY = "gr.algo-notice";
const ALGO_VERSION = "energy-simple";
function maybeAlgoNotice() {
  if (state.page !== "today" || !state.me.settings.show_food) return;
  try {
    if (localStorage.getItem(ALGO_KEY) === ALGO_VERSION) return;
    localStorage.setItem(ALGO_KEY, ALGO_VERSION);
  } catch (_) { return; }
  const t = document.createElement("div");
  t.className = "toast";
  t.setAttribute("role", "status");
  t.innerHTML = '<span>算法已更新：消耗改用手表数据并按你的体重校正，过去的达成已按新算法重新计算</span><button type="button" aria-label="关闭">×</button>';
  t.querySelector("button").onclick = () => t.remove();
  document.body.appendChild(t);
  setTimeout(() => t.remove(), 9000);
}
// 饮食数据变化后：清掉受影响的缓存（饮食、今日热量环、热量和体重趋势）。
// 改了当天的饮食记录时，服务器会删除那天的"今天吃完了"锁定（deficit-unify 3.1），这里只需重新加载
function foodChanged() {
  clearFoodCaches(); state.todayCache = {}; state.calCache = {};
  for (const k of Object.keys(state.trend.data)) if (/^(kcal|weight|eta):/.test(k)) delete state.trend.data[k];
}
// 饮食页的错误提示：优先显示在正在编辑的条目里，其次手动表单，都没有时弹窗（Codex PR 34）
// 最近称重的改、删（docs/specs/weight-fix.md 1）：改用输入框，删前确认
function weightClick(t) {
  const id = +(t.dataset.editWeight || t.dataset.delWeight);
  const w = (state.food.weights || []).find((x) => x.id === id);
  if (!w) return;
  const lt = localTime(w.ts_utc), when = `${lt.d.getMonth() + 1}月${lt.d.getDate()}日 ${lt.hm}`;
  if (t.dataset.delWeight) {
    if (!confirm(`删除 ${when} 的 ${w.weight_kg.toFixed(1)} kg？`)) return;
    return foodAction(() => api.deleteWeight(id), false);
  }
  const v = prompt(`修改 ${when} 的体重（kg）`, w.weight_kg.toFixed(1));
  if (v == null) return;
  const kg = parseFloat(v);
  if (!(kg >= 20 && kg <= 300)) { alert("请输入 20–300 之间的体重"); return; }
  return foodAction(() => api.patchWeight(id, { weight_kg: kg }), false);
}
function foodErr(msg) {
  const el = $("#editErr") || $("#logErr");
  if (el) el.textContent = msg; else alert(msg);
}
const FOOD_ERR = { too_many_combos: "常用组合最多 30 个，请先删除一些", day_out_of_range: "只能记录最近 7 天的饮食" };
async function foodAction(fn, intake = true) {
  const day = state.food.day;
  try { await fn(); foodChanged(intake ? day : null); await go("food"); }
  catch (e) {
    if (e instanceof AuthError || e instanceof Stale) return handle(e);
    foodErr(FOOD_ERR[e.message] || e.message);  // 出错时保留页面，不整页显示"加载失败"
  }
}

async function saveSetting(changes) {
  try {
    state.me = await api.settings(changes);
    applyStyle();
    if ("base_sleep_hours" in changes) { state.todayCache = {}; state.trend.data = {}; }
    render();
  } catch (e) { handle(e); }
}

document.addEventListener("click", async (e) => {
  const t = e.target.closest("[data-page],[data-range],[data-chart],[data-act],[data-back],[data-jump],[data-goto-act],[data-more],[data-toggle],[data-logout],[data-retry],[data-day-back],[data-meal],[data-add-item],[data-del-log],[data-incomplete],[data-goto-food],[data-edit-log],[data-edit-meal],[data-cancel-edit],[data-save-log],[data-sync-now],[data-garmin-form],[data-garmin-cancel],[data-garmin-test],[data-backfill],[data-member-form],[data-member-cancel],[data-pw-form],[data-pw-cancel],[data-log-combo],[data-del-combo],[data-edit-weight],[data-del-weight],[data-save-combo],[data-manual],[data-photo-start],[data-photo-close],[data-photo-del],[data-photo-go],[data-photo-back],[data-photo-size],[data-photo-share],[data-photo-remove],[data-photo-add],[data-photo-save],[data-finish-today],[data-undo-finish],[data-cal-month],[data-cal-day]");
  if (!t || !state.me) return;
  try {
    if (t.dataset.page) { window.scrollTo(0, 0); return go(t.dataset.page); }
    if (t.dataset.range) { state.trend.range = +t.dataset.range; return go("trend"); }
    if (t.dataset.chart) { state.trend.chart = t.dataset.chart; return go("trend"); }
    if (t.dataset.jump) { e.preventDefault(); document.getElementById(t.dataset.jump)?.scrollIntoView({ behavior: "smooth", block: "start" }); return; }
    if (t.dataset.gotoAct) { state.sport.selected = await api.activity(t.dataset.gotoAct); window.scrollTo(0, 0); return go("sport"); }
    if (t.dataset.act) { state.sport.selected = await api.activity(t.dataset.act); if (!wide()) window.scrollTo(0, 0); return render(); }
    if (t.hasAttribute("data-back")) { state.sport.selected = null; return render(); }
    if (t.hasAttribute("data-more")) { await loadActivities(false); return render(); }
    if (t.dataset.toggle) return saveSetting({ [t.dataset.toggle]: !state.me.settings[t.dataset.toggle] });
    if (t.hasAttribute("data-logout")) { await api.logout(); resetAccountState(); state.me = null; return loginView(); }
    if (t.dataset.dayBack) {
      if (!state.baseDay) return go("today");  // 日期基准被清空（例如刚同步完）：先重新加载
      state.todayDay = shiftDay(state.baseDay, +t.dataset.dayBack); return go("today");
    }
    if (t.hasAttribute("data-retry")) return go(state.page);
    if (t.dataset.meal) { state.food.meal = t.dataset.meal; return render(); }
    if (t.dataset.addItem) {
      const servings = readServings();
      if (servings == null) return;
      return foodAction(() => api.addLog({ day: state.food.day, meal: state.food.meal, food_item_id: +t.dataset.addItem, servings }));
    }
    if (t.dataset.editLog) { state.food.editing = +t.dataset.editLog; state.food.editMeal = null; state.food.editDraft = null; return render(); }
    if (t.dataset.editMeal) {
      // 切换餐别会重新渲染编辑框：先保存已经改过的份数和卡路里（Codex PR 17）
      state.food.editDraft = { servings: $("#editServings")?.value, kcal: $("#editKcal")?.value };
      state.food.editMeal = t.dataset.editMeal;
      return render();
    }
    if (t.hasAttribute("data-cancel-edit")) { state.food.editing = null; return render(); }
    if (t.dataset.saveLog) {
      const id = +t.dataset.saveLog, body = { servings: parseFloat($("#editServings").value) };
      if (!(body.servings >= 0.1 && body.servings <= 10)) { foodErr("份数要在 0.1 到 10 之间"); return; }
      const kcalEl = $("#editKcal"), kcal = parseFloat(kcalEl.value);
      if (Number.isNaN(kcal) || kcal < 0) { foodErr("卡路里要填 0 或以上的数字"); return; }
      if (String(Math.round(kcal)) !== kcalEl.dataset.orig) body.kcal = kcal;  // 改了卡路里才传，否则按份数换算
      if (state.food.editMeal) body.meal = state.food.editMeal;
      state.food.editing = null;
      return foodAction(() => api.patchLog(id, body));
    }
    if (t.dataset.delLog) return foodAction(() => api.deleteLog(+t.dataset.delLog));
    if (t.hasAttribute("data-manual")) { state.food.manual = !state.food.manual; return render(); }
    if (t.dataset.logCombo) return foodAction(() => api.logCombo(+t.dataset.logCombo, state.food.day, state.food.meal));
    if (t.dataset.delCombo) {
      const c = (state.food.cache[state.food.day]?.combos || []).find((x) => x.id === +t.dataset.delCombo);
      if (!confirm(`删除组合"${c ? c.name : ""}"？已记录的饮食不受影响。`)) return;
      return foodAction(() => api.deleteCombo(+t.dataset.delCombo));
    }
    if (t.dataset.saveCombo) return saveCombo(t.dataset.saveCombo);
    if (t.dataset.editWeight || t.dataset.delWeight) return weightClick(t);
    if (t.closest("[data-photo-start],[data-photo-close],[data-photo-del],[data-photo-go],[data-photo-back],[data-photo-size],[data-photo-share],[data-photo-remove],[data-photo-add],[data-photo-save]")) return photoClick(t);
    if (t.hasAttribute("data-incomplete")) {
      const cur = state.food.cache[state.food.day];
      return foodAction(() => api.setIncomplete(state.food.day, !cur.incomplete));
    }
    if (t.hasAttribute("data-goto-food")) return go("food");
    if (t.hasAttribute("data-finish-today")) return finishToday();
    if (t.hasAttribute("data-undo-finish")) return undoFinish();
    if (t.dataset.calMonth) { Object.assign(state.trend, { month: t.dataset.calMonth, calSel: null }); return go("trend"); }
    if (t.dataset.calDay) { state.trend.calSel = t.dataset.calDay; return render(); }
    if (t.hasAttribute("data-sync-now")) return syncNow();
    if (t.hasAttribute("data-garmin-form")) { Object.assign(ui(), { garminForm: true, garminErr: "", mfaId: null }); return render(); }
    if (t.hasAttribute("data-garmin-cancel")) { Object.assign(ui(), { garminForm: false, garminErr: "", mfaId: null }); return render(); }
    if (t.hasAttribute("data-garmin-test")) return garminTest();
    if (t.hasAttribute("data-backfill")) return startBackfill();
    if (t.hasAttribute("data-member-form")) { Object.assign(ui(), { memberForm: true, memberErr: "", memberMsg: "" }); return render(); }
    if (t.hasAttribute("data-member-cancel")) { ui().memberForm = false; return render(); }
    if (t.hasAttribute("data-pw-form")) { Object.assign(ui(), { pwForm: true, pwErr: "", pwMsg: "" }); return render(); }
    if (t.hasAttribute("data-pw-cancel")) { ui().pwForm = false; return render(); }
  } catch (err) { handle(err); }
});
document.addEventListener("submit", (e) => {
  if (!state.me) return;
  const forms = { garminForm: garminLogin, mfaForm: garminMfa, memberForm: addMember, pwForm: changePassword };
  if (forms[e.target.id]) { e.preventDefault(); forms[e.target.id](e.target); return; }
  if (e.target.id === "logForm") {
    e.preventDefault();
    const name = $("#logName").value.trim(), kcal = parseFloat($("#logKcal").value);
    const servings = readServings();
    if (servings == null) return;
    if (!name || Number.isNaN(kcal)) { foodErr("请填写食物名和卡路里"); return; }
    foodAction(() => api.addLog({ day: state.food.day, meal: state.food.meal, name, kcal: kcal * servings, servings, save_as_item: $("#saveItem").checked }));
  }
  if (e.target.id === "weightForm") {
    e.preventDefault();
    const kg = parseFloat($("#weightKg").value);
    if (!(kg >= 20 && kg <= 300)) { state.food.weightInfo = "请输入 20–300 之间的体重"; return render(); }
    foodAction(async () => { await api.addWeight(kg); state.food.weightInfo = `已记录 ${kg} kg`; }, false);
  }
});
document.addEventListener("input", (e) => {
  const flow = state.food?.photo, t = e.target;
  if (!flow) return;
  if (t.id === "photoHint") flow.hint = t.value;
  const target = flow.items[+(t.dataset?.photoName ?? t.dataset?.photoKcal)];
  if (target?.saved || flow.saving) return;  // 已保存的条目不能再改
  if (t.dataset?.photoName != null) flow.items[+t.dataset.photoName].name = t.value;
  if (t.dataset?.photoKcal != null) {
    const v = parseFloat(t.value);
    flow.items[+t.dataset.photoKcal].manualKcal = Number.isNaN(v) ? 0 : Math.round(v);
    const el = $("#photoTotal"); if (el) el.textContent = photo.totalKcal(flow.items).toLocaleString();  // 不重新渲染，保持输入焦点
  }
});
document.addEventListener("change", (e) => {
  if (e.target.matches?.("[data-photo-file]")) return addPhotoFiles(e.target);
  if (e.target.id === "photoCombo" && state.food.photo) { state.food.photo.saveCombo = e.target.checked; return; }
  if (e.target.matches?.("[data-food-day]")) { state.food.day = e.target.value; return go("food"); }
  if (e.target.matches?.("[data-goal]")) {
    const target = parseFloat($("#goalTarget").value), rate = parseFloat($("#goalRate").value);
    api.setGoal({ target_kg: Number.isNaN(target) ? null : target, weekly_rate_kg: rate, eat_back_pct: parseInt($("#goalEatBack").value, 10) })
      .then((g) => { state.goal = g; foodChanged(); render(); }).catch(handle);
    return;
  }
  const k = e.target.dataset?.setting;
  if (!k || !state.me) return;
  const v = k === "base_sleep_hours" ? parseFloat(e.target.value) : e.target.value;
  saveSetting({ [k]: v });
});
window.addEventListener("hashchange", () => { if (state.me) { const h = location.hash.slice(1); if (h !== state.page && PAGES.some(([k]) => k === h)) go(h); } });
matchMedia("(prefers-color-scheme: dark)").addEventListener?.("change", () => state.me && render());

// 图表提示：鼠标悬停显示；手机上点按显示，点别处隐藏
const tipEl = () => $("#tip");
function showTip(target, x, y) {
  const el = tipEl(); el.textContent = target.dataset.tip; el.hidden = false;
  const w = el.offsetWidth / 2 + 8;
  el.style.left = Math.min(window.innerWidth - w, Math.max(w, x)) + "px";
  el.style.top = Math.max(40, y) + "px";
}
document.addEventListener("pointermove", (e) => {
  if (e.pointerType !== "mouse") return;
  const t = e.target.closest?.("[data-tip]");
  if (t) showTip(t, e.clientX, e.clientY); else tipEl().hidden = true;
});
document.addEventListener("pointerdown", (e) => {
  if (e.pointerType === "mouse") return;
  const t = e.target.closest?.("[data-tip]");
  if (t) showTip(t, e.clientX, e.clientY); else tipEl().hidden = true;
});
window.addEventListener("scroll", () => { tipEl().hidden = true; }, { passive: true });

function start() { applyStyle(); go(state.page); }

(async () => {
  try {
    state.me = await api.me();
    state.page = location.hash.slice(1) || state.me.settings.default_page;
    start();
  } catch (e) {
    if (e instanceof AuthError) loginView(); else showError(e);
  }
})();
