// 今日缺口卡片（今日页与饮食页顶部共用，docs/specs/deficit-streak.md 3.1、deficit-unify 4.2）
// 只回答两件事："还可以吃多少（或超出多少）"和"按现在吃的，今天结束时缺口多少"，两者基于同一个预计全天消耗。
// 每个数字旁边有 ⓘ，点开是代入当天数值的算式。
import { budgetInfo, burnInfo, deficitInfo, remainingInfo } from "./explain.js";

const n0 = (v) => (v == null ? "—" : Math.round(v).toLocaleString());

// 进度条下方、明细后面的提示。finish = 今天的"今天吃完了"锁定（服务器给出，deficit-unify 3.3）
function tip(en, isToday, finish) {
  const D = en.target_deficit, a = en.deficit_today, left = en.remaining_kcal;
  if (isToday && finish) {
    if (finish.met) return '<div class="dc-tip good">今天已达成 ✅ 已锁定，明早数据同步后也不会变</div>';
    const over = Math.max(0, (finish.intake_kcal || 0) - (finish.budget_raw_kcal || 0));
    return `<div class="dc-tip warn">今天差 <b>${n0(over)}</b>，明天继续 💪${a > 0 ? `<br><span class="reason">缺口 ${n0(a)} 依然在帮你减重</span>` : ""}</div>`;
  }
  if (left >= 0) {
    if (a < D) return "";  // 只在触发安全下限时出现，由下限提示说明
    return isToday
      ? `<div class="dc-tip good">照现在的节奏，剩下的控制在 <b>${n0(left)}</b> kcal 以内就能达成。吃完了记得点"今天吃完了"</div>`
      : '<div class="dc-tip good">当天达成 ✅</div>';
  }
  if (!isToday) return `<div class="dc-tip warn">当天差 <b>${n0(D - a)}</b> 没有达成</div>`;
  const still = a > 0 ? `<br><span class="reason">走不完也不要紧，缺口 ${n0(a)} 依然在帮你减重</span>` : "";
  return `<div class="dc-tip warn">多走约 <b>${n0(en.steps_equiv)}</b> 步（快走约 ${en.walk_minutes} 分钟）就能补回${still}</div>`;
}

// 吃回只作用在比平时多做的运动上（deficit-unify 2）：运动比平时少时额度按实际消耗算，不另外说明
function eatBack(en, isToday) {
  const x = en.extra_exercise_kcal, y = en.eat_back_kcal;
  if (x == null || y == null || x <= 0 || Math.round(y) === 0) return "";
  return `<p class="reason">${isToday ? "今天" : "当天"}运动比平时多 ${n0(x)} → 吃回 ${n0(y)}</p>`;
}

// 每日反馈（docs/specs/weight-fix.md 6.2）：只在今天、有缺口时显示，不出现负数
function feedback(en, isToday) {
  if (!isToday || en.fat_g_today == null) return "";
  const text = en.eta_gain_days == null
    ? `按现在吃的，今天 ≈ 减脂 ${en.fat_g_today} 克`
    : `按现在吃的，今天 ≈ 减脂 ${en.fat_g_today} 克，让目标近了 ${en.eta_gain_days} 天`;
  return `<p class="reason good">${text}</p>`;
}

/**
 * en：/api/today 或 /api/food 的 energy。
 * opts.isToday：看的是不是今天；opts.buttons：底部按钮的 HTML（只有今日页传）
 * "今天吃完了"的锁定读 en.finish（服务器）
 */
export function deficitCard(en, { isToday, buttons = "", id = "" } = {}) {
  const D = en.target_deficit;
  const head = `<h2>${isToday ? "今日缺口" : "当天缺口"} <span class="reason">目标 ${n0(D)} kcal</span></h2>`;
  if (en.suggested_kcal == null || en.projected_burn == null) {
    return `<section class="card dc"${id ? ` id="${id}"` : ""}>${head}
      <p class="reason">${isToday ? "今天还没有手表数据，暂时算不出额度" : "这天没有手表消耗数据，不计入"}</p>
      <dl class="dc-rows"><dt>已吃</dt><dd class="num">${n0(en.intake_kcal)}</dd></dl>${buttons}</section>`;
  }
  const left = en.remaining_kcal, a = en.deficit_today, over = left < 0;
  const pct = D > 0 ? Math.max(0, Math.min(1, a / D)) : 0;
  const big = over
    ? `<div class="dc-big over"><span class="reason">超出</span><span class="num">${n0(-left)}</span><span class="reason">kcal</span></div>`
    : `<div class="dc-big"><span class="reason">还可以吃</span><span class="num">${n0(left)}</span><span class="reason">kcal</span>${remainingInfo(en)}</div>`;
  return `<section class="card dc"${id ? ` id="${id}"` : ""}>${head}
    ${big}
    <div class="meter dc-meter"><i style="width:${pct * 100}%;background:var(${a >= D ? "--good" : "--warn"})"></i></div>
    <div class="row dc-meter-lab"><span>${isToday ? "今天结束时预计缺口" : "当天缺口"} <b class="num">${n0(a)}</b>${deficitInfo(en, isToday)}</span><span>目标 ${n0(D)}</span></div>
    ${feedback(en, isToday)}
    <dl class="dc-rows">
      <dt>已吃</dt><dd class="num">${n0(en.intake_kcal)}</dd>
      <dt>${isToday ? "预计全天消耗" : "全天消耗"}</dt><dd class="num">${n0(en.projected_burn)}${burnInfo(en, isToday)}</dd>
      <dt>${isToday ? "今日可吃额度" : "当天可吃额度"}</dt><dd class="num">${n0(en.suggested_kcal)}${budgetInfo(en, isToday)}</dd>
    </dl>
    ${tip(en, isToday, en.finish)}
    ${eatBack(en, isToday)}
    ${en.floor_applied ? `<p class="reason">目标减重速度过快，已按安全下限 ${n0(en.suggested_kcal)} kcal 给出额度</p>` : ""}
    ${buttons}</section>`;
}
