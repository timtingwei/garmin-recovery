import { esc } from "../util.js";

export const MEAL_NAMES = { breakfast: "早餐", lunch: "午餐", dinner: "晚餐", snack: "加餐" };
const SERVINGS = [0.5, 1, 1.5, 2];
const round = (v) => (v == null ? "—" : Math.round(v).toLocaleString());

// 按当前时间推荐一个餐别
export function defaultMeal() {
  const h = new Date().getHours();
  return h < 10 ? "breakfast" : h < 15 ? "lunch" : h < 21 ? "dinner" : "snack";
}

// 修改一条已有记录：餐别、份数、卡路里（PATCH）。只改份数时服务器按比例换算卡路里
function editor(f, x) {
  const d = f.editDraft || {};  // 切换餐别前已经改过的值
  const curServ = d.servings != null ? parseFloat(d.servings) : x.servings;
  const curKcal = d.kcal != null && d.kcal !== "" ? d.kcal : Math.round(x.kcal);

  return `<div class="edit-log">
    <b>${esc(x.name)}</b>
    <div class="seg" role="group" aria-label="餐别">${Object.entries(MEAL_NAMES).map(([m, n]) => `<button type="button" data-edit-meal="${m}" aria-pressed="${(f.editMeal || x.meal) === m}">${n}</button>`).join("")}</div>
    <div class="row" style="flex-wrap:nowrap;gap:8px">
      <input id="editServings" type="number" inputmode="decimal" min="0.1" max="10" step="0.1" value="${curServ}" aria-label="份数" style="width:5em"><span class="act-meta">份</span>
      <input id="editKcal" type="number" inputmode="numeric" min="0" max="10000" value="${esc(curKcal)}" data-orig="${Math.round(x.kcal)}" aria-label="卡路里" style="flex:1;min-width:0">
      <span class="act-meta">kcal</span>
    </div>
    <p class="act-meta">只改份数时，卡路里会按比例自动换算</p>
    <div class="err" id="editErr"></div>
    <div class="row" style="justify-content:flex-start;gap:8px"><button class="add" data-save-log="${x.id}">保存</button><button class="more" style="width:auto;margin:0;padding:6px 14px" data-cancel-edit>取消</button></div>
  </div>`;
}

export function render(state, data) {
  const f = state.food, e = data.energy, over = e.status === "over";
  const days = [...Array(7)].map((_, i) => {
    const d = new Date(state.baseDay + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() - i);
    const iso = d.toISOString().slice(0, 10);
    return `<option value="${iso}" ${iso === data.day ? "selected" : ""}>${i === 0 ? "今天" : i === 1 ? "昨天" : iso.slice(5).replace("-", "月") + "日"}</option>`;
  }).join("");
  const missing = ["breakfast", "lunch", "dinner"].filter((m) => !e.meals[m].count);
  const hint = data.day === state.baseDay && missing.length && new Date().getHours() >= 20 && !data.incomplete
    ? `<p class="reason">今天还没有记录${missing.map((m) => MEAL_NAMES[m]).join("、")}</p>` : "";

  const meals = Object.entries(MEAL_NAMES).map(([m, name]) => {
    const rows = data.logs.filter((x) => x.meal === m).map((x) => f.editing === x.id ? editor(f, x) : `
      <div class="meal"><span class="k"></span><button class="link" data-edit-log="${x.id}" title="点击修改">${esc(x.name)}${x.servings !== 1 ? ` <span class="act-meta">× ${x.servings}</span>` : ""}</button>
        <span class="num">${round(x.kcal)} kcal <button class="x" data-del-log="${x.id}" aria-label="删除">×</button></span></div>`).join("");
    return `<div class="meal"><span class="k">${name}</span><span class="act-meta">${e.meals[m].count ? `<button class="link" data-save-combo="${m}">存为组合</button>` : "还没有记录"}</span><span class="num">${e.meals[m].count ? round(e.meals[m].kcal) + " kcal" : ""}</span></div>${rows}`;
  }).join("");

  const items = data.items.map((it) => `<button class="chip" data-add-item="${it.id}" title="${esc(it.serving_desc || "")}">${esc(it.name)} · ${round(it.kcal_per_serving)}</button>`).join("")
    ;
  const servingOpts = SERVINGS.map((v) => `<option value="${v}" ${v === 1 ? "selected" : ""}>${v} 份</option>`).join("") + '<option value="custom">自定义…</option>';

  const mealSeg = `<div class="seg" role="group" aria-label="餐别">${Object.entries(MEAL_NAMES).map(([m, n]) => `<button type="button" data-meal="${m}" aria-pressed="${f.meal === m}">${n}</button>`).join("")}</div>`;
  const combos = (data.combos || []).map((c) => `<span class="combo"><button class="chip" data-log-combo="${c.id}" title="${esc(c.items.map((i) => i.name).join("、"))}">${esc(c.name)} · ${round(c.kcal)}</button><button class="x" data-del-combo="${c.id}" aria-label="删除组合 ${esc(c.name)}">×</button></span>`).join("");
  const manual = f.manual ? `
      <form class="add-form" id="logForm">
        <input id="logName" placeholder="吃了什么" maxlength="80" autocomplete="off">
        <div class="row" style="flex-wrap:nowrap;gap:8px"><input id="logKcal" type="number" inputmode="numeric" min="0" max="10000" placeholder="卡路里" style="flex:1;min-width:0">
          <select id="logServings">${servingOpts}</select></div>
        <label class="check"><input type="checkbox" id="saveItem"> 存为常用</label>
        <div class="err" id="logErr"></div>
        <button type="submit" class="primary">记录到${MEAL_NAMES[f.meal]}</button>
        <button type="button" class="more" data-manual>收起</button>
      </form>` : "";

  return `
  <div class="page-head"><h1>饮食</h1><select id="foodDay" data-food-day aria-label="日期">${days}</select></div>
  <div class="grid food">
    <section class="card">
      <h2>${data.day === state.baseDay ? "今日" : data.day.slice(5).replace("-", "月") + "日"}热量</h2>
      <div class="row"><span>已吃 <span class="big">${round(e.intake_kcal)}</span> / 建议 ${round(e.suggested_kcal)} kcal</span>
        ${e.suggested_kcal != null ? `<span class="pill ${over ? "bad" : "good"}">${over ? "超出 " + round(-e.remaining_kcal) : "还可以吃 " + round(e.remaining_kcal)}</span>` : ""}</div>
      <div class="meter" style="margin:10px 0 6px"><i style="width:${Math.min(100, (e.ratio || 0) * 100)}%;background:var(${over ? "--bad" : "--intake"})"></i></div>
      <div class="legend"><span>${data.day === state.baseDay ? "预计消耗" : "消耗"} ${round(e.projected_burn)}</span><span>今日缺口 ${round(e.deficit_today)} / 目标 ${round(e.target_deficit)}</span></div>
      ${e.remaining_deficit == null ? "" : e.remaining_deficit > 0 ? `<p class="sub">缺口还差 <b>${round(e.remaining_deficit)}</b>：少吃 ${round(e.remaining_deficit)} kcal，或多走约 ${round(e.steps_equiv)} 步（${e.walk_minutes} 分钟）</p>`
        : `<p class="sub">今日缺口目标已完成${data.day === state.baseDay && e.remaining_kcal > 0 ? `，还可以再吃 ${round(e.remaining_kcal)} kcal` : ""}</p>`}
      ${e.eat_back_kcal > 0 ? `<p class="sub">今天运动多消耗 ${round(e.extra_exercise_kcal)} → 可多吃 ${round(e.eat_back_kcal)}</p>` : ""}
      ${e.floor_applied ? '<p class="reason">目标减重速度过快，已按安全下限给出建议</p>' : ""}
      ${e.calibration_reason ? "" : '<p class="reason">建议摄入已按你的实际体重变化校准</p>'}
    </section>
    <section class="card" id="foodActions">
      <h2>记录到</h2>
      ${mealSeg}
      ${state.vision?.enabled ? `<button type="button" class="primary wide photo-btn" data-photo-start><svg width="20" height="20" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 8h3l2-3h6l2 3h3v11H4z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/><circle cx="12" cy="13" r="3.5" fill="none" stroke="currentColor" stroke-width="2"/></svg>拍照记录${MEAL_NAMES[f.meal]}</button>` : ""}
      <div class="foods" style="margin-top:12px">${combos}${items}${f.manual ? "" : '<button class="chip add-chip" data-manual>+ 手动添加</button>'}</div>
      ${combos || data.items.length ? "" : '<p class="reason">点"+ 手动添加"记录；某一餐记好后可以"存为组合"，以后一键记录</p>'}
      ${manual}
    </section>
    <section class="card">
      <h2>各餐记录</h2>
      ${hint}
      ${meals}
      <div class="set"><span class="k">这天没记全<small>打开后这天不计入校准和预计天数</small></span><button class="toggle ${data.incomplete ? "" : "off"}" data-incomplete aria-pressed="${data.incomplete}" aria-label="这天没记全"></button></div>
    </section>
    <section class="card">
      <h2>记录体重</h2>
      <form class="row" id="weightForm" style="flex-wrap:nowrap;gap:8px">
        <input id="weightKg" type="number" inputmode="decimal" step="0.1" min="20" max="300" placeholder="体重 kg" style="flex:1;min-width:0">
        <button type="submit" class="add">记录</button>
      </form>
      <p class="sub" id="weightInfo">${f.weightInfo || ""}</p>
    </section>
  </div>`;
}
