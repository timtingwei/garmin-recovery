// ⓘ 计算过程弹层（docs/specs/deficit-unify.md 4.2、docs/specs/energy-simple.md 5）
// 每个弹层：公式一行 + 代入数值一行 + 结果；底部链接到算法说明页对应一节。
// 弹层用 <details>，点 ⓘ 展开、再点收起，不需要额外的点击处理。
import { esc } from "./util.js";

const n0 = (v) => (v == null ? "—" : Math.round(v).toLocaleString());
const f1 = (v) => (v == null ? "—" : (Math.round(v * 10) / 10).toFixed(1));
const f2 = (v) => (v == null ? "—" : (Math.round(v * 100) / 100).toFixed(2));
const f3 = (v) => (v == null ? "—" : (Math.round(v * 1000) / 1000).toFixed(3));
// c 和每天的体重速度用 4 位：乘出来与显示值差 ≤ 1（体重速度 × 7700 的误差 ≤ 0.39，Codex PR 65）
const f4 = (v) => (v == null ? "—" : (Math.round(v * 10000) / 10000).toFixed(4));
// 速度按 4 位有效数字显示：下降很慢时天数对速度很敏感，3 位小数会让手算差好几天（Codex PR 65）
const sig = (v) => (v == null ? "—" : Number(v.toPrecision(4)).toString());
const md = (iso) => `${+iso.slice(5, 7)}/${+iso.slice(8, 10)}`;
// 负数加括号，代入时不会和减号混在一起
const paren = (s, v) => (v < 0 ? `(${s})` : s);

/** 一个 ⓘ：body 是弹层内容，href 是算法说明页对应一节（/algorithms.html#…） */
export function info(body, href, label = "查看计算过程") {
  const more = href ? `<p class="ix-more"><a href="${href}" target="_blank" rel="noopener">算法说明 ›</a></p>` : "";
  return `<details class="ix"><summary aria-label="${label}">ⓘ</summary><div class="ix-body">${body}${more}</div></details>`;
}

// 公式一行 + 代入一行 + 结果
const eq = (formula, sub, result) =>
  `<div class="ix-eq"><div>${formula}</div><div class="ix-sub">= ${sub}</div><div class="ix-res">= <b>${result}</b></div></div>`;
const note = (html) => `<p class="ix-note">${html}</p>`;
const corrLine = (en) => (en.correction?.sentence ? note(`校正：${esc(en.correction.sentence)}`) : "");

// ------------------------------------------------------------ 今日 / 当天缺口卡片

/** 全天消耗：今天为预计全天消耗 Ĉ 的拆分，过去的日子为 c × 手表消耗 W */
export function burnInfo(en, isToday) {
  const b = en.burn_breakdown;
  if (!b) return "";
  const c = b.c ?? 1;
  let rows, formula;
  if (b.kind === "today") {
    formula = "全天消耗 = (基础代谢 + 已发生的日常活动 + 剩下时间按平时补 + 运动) × 校正";
    const pct = Math.round((1 - (b.fraction ?? 1)) * 100);
    rows = [
      ["基础代谢（Garmin）", b.bmr],
      ["+ 已发生的日常活动", b.active_so_far],
      [`+ 剩下 ${pct}% 的时间按平时补`, b.rest_fill],
      ["+ 运动", b.exercise],
    ];
  } else {
    formula = "全天消耗 = (Garmin 活动消耗 + Garmin 基础代谢) × 校正";
    rows = [["Garmin 活动消耗（含运动）", b.garmin_active], ["+ Garmin 基础代谢", b.garmin_bmr]];
  }
  const watch = rows.reduce((s, [, v]) => s + Math.round(v || 0), 0);
  const table = `<table class="ix-tab">${rows.map(([k, v]) => `<tr><td>${k}</td><td class="num">${n0(v)}</td></tr>`).join("")}
    <tr class="sum"><td>手表消耗</td><td class="num">${n0(watch)}</td></tr>
    <tr><td>× 校正 c</td><td class="num">${f4(c)}</td></tr></table>`;
  const name = isToday ? "预计全天消耗" : "全天消耗";
  return info(
    `<p><b>${name}</b></p><div>${formula}</div>${table}${eq("全天消耗 = 手表消耗 × 校正", `${n0(watch)} × ${f4(c)}`, n0(b.total))}${corrLine(en)}`,
    "/algorithms.html#watch",
  );
}

/** 缺口 = 全天消耗 − 已吃 */
export function deficitInfo(en, isToday) {
  const formula = isToday ? "缺口 = 预计全天消耗 − 已吃" : "缺口 = 全天消耗 − 已吃";
  const ok = en.deficit_today >= en.target_deficit;
  return info(
    eq(formula, `${n0(en.projected_burn)} − ${n0(en.intake_kcal)}`, n0(en.deficit_today))
      + note(`目标缺口 ${n0(en.target_deficit)}：${ok ? "已够 ✅" : `还差 ${n0(en.target_deficit - en.deficit_today)}`}`)
      + corrLine(en),
    "/algorithms.html#budget",
  );
}

/** 额度 = 全天消耗 − 目标缺口 − 没吃回的多做运动 */
export function budgetInfo(en, isToday) {
  const c = en.correction?.c ?? 1, x = en.extra_exercise_kcal, back = en.eat_back_kcal || 0;
  const more = x != null && x > 0 ? c * x : 0, kept = Math.max(0, more - back);
  const formula = isToday ? "额度 = 预计全天消耗 − 目标缺口 − 没吃回的多做运动" : "额度 = 全天消耗 − 目标缺口 − 没吃回的多做运动";
  const why = x == null ? "还没有 14 天的运动数据，不算多做的运动"
    : x > 0 ? `运动比平时多 ${n0(x)}，按吃回比例吃回 ${n0(back)}，其余 ${n0(kept)} 不吃回`
    : "运动不比平时多，不用扣";
  const raw = en.budget_raw_kcal;
  const floor = en.floor_applied ? note(`算出的额度 ${n0(raw)} 低于安全下限，按安全下限 ${n0(en.suggested_kcal)} 给出`) : "";
  return info(
    eq(formula, `${n0(en.projected_burn)} − ${n0(en.target_deficit)} − ${n0(kept)}`, n0(raw)) + note(why) + floor + corrLine(en),
    "/algorithms.html#budget",
  );
}

/** 还可以吃 = 额度 − 已吃 */
export function remainingInfo(en) {
  return info(
    eq("还可以吃 = 额度 − 已吃", `${n0(en.suggested_kcal)} − ${n0(en.intake_kcal)}`, n0(en.remaining_kcal))
      + note("小于 0 表示超出额度"),
    "/algorithms.html#budget",
  );
}

// ------------------------------------------------------------ 还要多少天（energy-simple 5）

/** ex：weight_progress.explain（趋势页为 progress 本身） */
export function etaInfo(ex) {
  if (!ex || ex.remaining_kg == null) return "";
  const R = ex.remaining_kg;
  const step1 = eq("剩余 = 趋势体重 − 目标", `${f3(ex.trend_kg)} − ${f2(ex.target_kg)}`, `${f3(R)} kg`)
    + (ex.latest_kg != null ? note(`最近一次称重 ${f2(ex.latest_kg)} kg。趋势线是平滑后的体重，单次称重会受水分影响`) : "");
  if (R <= 0) return info(`${step1}${note("已达成目标体重")}`, "/algorithms.html#eta");
  const rows = (ex.weigh_ins || []).map((w) => w.used
    ? `<tr><td>${md(w.day)}</td><td class="num">${f2(w.kg)}</td><td></td></tr>`
    : `<tr class="off"><td>${md(w.day)}</td><td class="num">${f2(w.kg)}</td><td>和前一天趋势相差 ≥ 2 kg，已排除</td></tr>`).join("");
  const n = (ex.weigh_ins || []).filter((w) => w.used).length;
  let step2, step3;
  if (ex.mode === "actual") {
    const v = ex.rate_kg_per_week;
    step2 = `<p><b>速度</b>：最近 4 周 ${n} 次称重的回归 = ${sig(v)} kg/周</p>`;
    step3 = v == null || v >= 0 ? note("最近 4 周体重没有下降，暂时算不出天数")
      : eq("天数 = 剩余 ÷ (−v ÷ 7)", `${f3(R)} ÷ (${sig(-v)} ÷ 7) = ${f1(R / (-v / 7))}`, `${ex.days} 天（向上取整）`);
  } else {
    step2 = `<p><b>速度</b>：按计划每周 ${ex.plan_rate_kg} kg；称满 2 周、至少 4 次后改按实际（最近 4 周有效称重 ${n} 次，首末相隔 ${ex.span_days} 天）</p>`;
    step3 = ex.plan_rate_kg > 0 ? eq("天数 = 剩余 ÷ (每周目标 ÷ 7)", `${f3(R)} ÷ (${ex.plan_rate_kg} ÷ 7) = ${f1(R / (ex.plan_rate_kg / 7))}`, `${ex.days} 天（向上取整）`) : "";
  }
  const table = rows ? `<table class="ix-tab"><tr><th>日期</th><th>体重</th><th></th></tr>${rows}</table>` : "";
  const early = ex.note === "early" ? note("前几周含较多水分，通常偏快") : "";
  return info(`${step1}${step2}${table}${step3}${early}`, "/algorithms.html#eta");
}

// ------------------------------------------------------------ 我的 → 手表校正（energy-simple 1.3）

export function correctionInfo(cor) {
  if (!cor) return "";
  const win = cor.window_start ? `${md(cor.window_start)}–${md(cor.window_end)}` : "—";
  if (cor.reason) {
    return info(
      `<p>${esc(cor.sentence)}</p>
      <table class="ix-tab"><tr><td>窗口</td><td>${win}</td></tr>
      <tr><td>记全的日子</td><td class="num">${cor.logged_days} / ${cor.need_logged} 天</td></tr>
      <tr><td>有效称重</td><td class="num">${cor.weigh_ins} / ${cor.need_weigh_ins} 次</td></tr>
      <tr><td>首末称重相隔</td><td class="num">${cor.span_days} / ${cor.need_span} 天</td></tr></table>
      ${note("开始记录后头 14 天含较多水分变化，不用来校正。满足条件后每周一更新一次")}`,
      "/algorithms.html#correction",
    );
  }
  const b = cor.rate_kg_per_week == null ? null : cor.rate_kg_per_week / 7;
  return info(
    `${eq("平均摄入 Ī = 记全日子的摄入之和 ÷ 天数", `窗口 ${win} 里记全 ${cor.logged_days} 天`, `${n0(cor.avg_intake)} kcal`)}
    ${eq("体重速度 b = 有效称重的回归斜率", `${cor.weigh_ins} 次称重，每周 ${f3(cor.rate_kg_per_week)} kg`, `${b == null ? "—" : f4(b)} kg/天`)}
    ${eq("实际消耗 = 平均摄入 − 体重速度 × 7700", `${n0(cor.avg_intake)} − ${paren(f4(b), b)} × 7700`, `${n0(cor.implied_burn)} kcal`)}
    ${eq("c = 实际消耗 ÷ 手表平均消耗（限 0.70–1.30）", `${n0(cor.implied_burn)} ÷ ${n0(cor.avg_watch)} = ${f4(cor.raw_ratio)}`, f4(cor.c))}
    ${cor.clamped ? note("已到调整上限 30%，请检查 Garmin 资料里的体重、身高、年龄") : ""}
    ${note("每周一用最近 4 周的数据更新一次，一周内不变")}`,
    "/algorithms.html#correction",
  );
}

// ------------------------------------------------------------ 月历某天、热量趋势

/** 月历详情：缺口 = 全天消耗 − 已吃（与当天卡片同一口径） */
export function calendarInfo(d) {
  if (d.deficit == null || d.projected_burn == null) return "";
  return info(eq("缺口 = 全天消耗 − 已吃", `${n0(d.projected_burn)} − ${n0(d.intake)}`, n0(d.deficit)), "/algorithms.html#budget");
}

/** 热量趋势：points 里 value（统一缺口）不为 null 的日子 */
export function avgDeficitInfo(points) {
  const used = points.filter((p) => p.value != null);
  if (!used.length) return "";
  const sum = used.reduce((s, p) => s + Math.round(p.value), 0);
  const rows = used.map((p) => `<tr><td>${md(p.day)}</td><td class="num">${n0(p.burn)}</td><td class="num">${n0(p.intake)}</td><td class="num">${n0(p.value)}</td></tr>`).join("");
  return info(
    `${eq("平均缺口 = 计入日子的缺口之和 ÷ 天数", `${n0(sum)} ÷ ${used.length}`, n0(sum / used.length))}
    <table class="ix-tab"><tr><th>日期</th><th>消耗</th><th>摄入</th><th>缺口</th></tr>${rows}</table>
    ${note("缺口 = 全天消耗 − 已吃。只计入饮食记全、有手表数据的日子，今天不计入")}`,
    "/algorithms.html#budget",
  );
}

export function theoreticalInfo(points) {
  const used = points.filter((p) => p.value != null);
  if (!used.length) return "";
  const sum = used.reduce((s, p) => s + Math.round(p.value), 0);
  return info(eq("理论减重 = Σ缺口 ÷ 7700", `${n0(sum)} ÷ 7700（${used.length} 天）`, `${f1(sum / 7700)} kg`)
    + note("每公斤脂肪约 7700 kcal。和体重秤上的变化不同，因为体重还受水分影响"), "/algorithms.html#budget");
}
