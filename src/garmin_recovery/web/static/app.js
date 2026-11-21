import { AuthError, api } from "./api.js";
import * as food from "./pages/food.js";
import * as me from "./pages/me.js";
import * as sport from "./pages/sport.js";
import * as today from "./pages/today.js";
import * as trend from "./pages/trend.js";

const $ = (s) => document.querySelector(s);
const ICONS = {
  today: '<path d="M12 3a9 9 0 1 0 9 9" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><circle cx="12" cy="12" r="3.2" fill="currentColor"/>',
  trend: '<path d="M3 17l5-6 4 3 7-9" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
  food: '<path d="M7 3v8M5 3v5a2 2 0 0 0 4 0V3M7 11v10M16 3c-2 2-2 7 0 9v9" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
  sport: '<circle cx="14" cy="4.5" r="2" fill="currentColor"/><path d="M6 21l4-6 3 2v4M8 11l3-3 3 3 3 1M11 8l-1 5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
  me: '<circle cx="12" cy="8" r="4" fill="none" stroke="currentColor" stroke-width="2"/><path d="M4 21c1-4 4.5-6 8-6s7 2 8 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
};
const PAGES = [["today", "今日"], ["trend", "趋势"], ["food", "饮食"], ["sport", "运动"], ["me", "我的"]];
const state = {
  me: null, page: "today",
  today: null, trend: { chart: "recovery", range: 30, data: {} },
  sport: { items: [], more: false, selected: null, loaded: false },
  family: null,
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
  $("#main").innerHTML = `<div class="empty">加载失败：${e.message || e}<br><button class="more" data-retry>重试</button></div>`;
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
      state.me = await api.login($("#username").value.trim(), $("#password").value);
      state.page = location.hash.slice(1) || state.me.settings.default_page;
      start();
    } catch (err) {
      $("#loginErr").textContent = err.status === 401 ? "用户名或密码错误（连续输错 5 次会锁定 15 分钟）" : "登录失败：" + err.message;
    }
  });
}

async function load() {
  const p = state.page;
  if (p === "today" && !state.today) state.today = await api.today();
  if (p === "trend") {
    const { chart, range, data } = state.trend, key = `${chart}:${range}`;
    if (!["kcal", "weight"].includes(chart) && !data[key]) data[key] = await api.trends(chart, range);
  }
  if (p === "sport" && !state.sport.loaded) await loadActivities(true);
  if (p === "me" && state.me.is_admin && !state.family) state.family = await api.family();
}
async function loadActivities(reset) {
  const s = state.sport, before = reset ? null : s.items.at(-1)?.start_utc;
  const { items } = await api.activities(before, 30);
  s.items = reset ? items : s.items.concat(items);
  s.more = items.length === 30; s.loaded = true;
  if (reset && wide() && items.length && !s.selected) s.selected = await api.activity(items[0].id);
}

function render() {
  nav();
  const p = state.page;
  const loading = '<div class="loading">加载中…</div>';
  const html = p === "today" ? (state.today ? today.render(state, state.today) : loading)
    : p === "sport" && !state.sport.loaded ? loading
    : p === "trend" ? trend.render(state, state.trend.data[`${state.trend.chart}:${state.trend.range}`])
    : p === "food" ? food.render(state)
    : p === "sport" ? sport.render(state)
    : me.render(state, state.family);
  $("#main").innerHTML = html;
}

async function go(page) {
  if (!PAGES.some(([k]) => k === page)) page = state.me.settings.default_page;
  state.page = page;
  try { history.replaceState(null, "", "#" + page); } catch (_) {}
  render();
  try { await load(); render(); } catch (e) { handle(e); }
}
function handle(e) {
  if (e instanceof AuthError) { state.me = null; loginView("登录已过期，请重新登录"); }
  else showError(e);
}

async function saveSetting(changes) {
  try {
    state.me = await api.settings(changes);
    applyStyle();
    if ("base_sleep_hours" in changes) { state.today = null; state.trend.data = {}; }
    render();
  } catch (e) { handle(e); }
}

document.addEventListener("click", async (e) => {
  const t = e.target.closest("[data-page],[data-range],[data-chart],[data-act],[data-back],[data-jump],[data-goto-act],[data-more],[data-toggle],[data-logout],[data-retry]");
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
    if (t.hasAttribute("data-logout")) { await api.logout(); state.me = null; return loginView(); }
    if (t.hasAttribute("data-retry")) return go(state.page);
  } catch (err) { handle(err); }
});
document.addEventListener("change", (e) => {
  const k = e.target.dataset?.setting;
  if (!k || !state.me) return;
  const v = k === "base_sleep_hours" ? parseFloat(e.target.value) : e.target.value;
  saveSetting({ [k]: v });
});
window.addEventListener("hashchange", () => { if (state.me) { const h = location.hash.slice(1); if (h !== state.page && PAGES.some(([k]) => k === h)) go(h); } });
matchMedia("(prefers-color-scheme: dark)").addEventListener?.("change", () => state.me && render());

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
