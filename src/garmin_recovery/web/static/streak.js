// 连续达成卡片（今日页，docs/specs/deficit-streak.md 3.2）
// 后端给 energy.streak = {current（截至昨天）, yesterday_met, best（今天之前 365 天）}；
// "今天是否达成"由前端判断：今天点了"今天吃完了"（且之后已吃合计没变）且 预计缺口 ≥ 目标缺口。
// "今天吃完了"和"已庆祝"只记在本设备的 localStorage 里，不影响任何计算。

export const MILES = [3, 7, 14, 30];
const BADGE = { 3: "🥉", 7: "🥈", 14: "🥇", 30: "🏆" };
const DONE_KEY = "gr.done";          // {user, day, intake}
const CELEBRATED_KEY = "gr.celebrated";  // {[user]: 最近一次庆祝过的日期}

function read(key) {
  try { return JSON.parse(localStorage.getItem(key) || "null"); } catch (_) { return null; }
}
function write(key, v) {
  try { localStorage.setItem(key, JSON.stringify(v)); } catch (_) {}
}
const sameKcal = (a, b) => Math.round(a || 0) === Math.round(b || 0);

// 今天的"今天吃完了"是否有效：同一个人、同一天、点击后已吃合计没变（又记了或删了吃的 = 取消）
// 发现合计变了就删除记录（持久取消），之后合计恢复原值也不会自动恢复确认（Codex PR 47）
export function isDone(user, day, intake) {
  const d = read(DONE_KEY);
  if (!d || d.user !== user || d.day !== day) return false;
  if (!sameKcal(d.intake, intake)) { clearDone(); return false; }
  return true;
}
export function markDone(user, day, intake) { write(DONE_KEY, { user, day, intake: Math.round(intake || 0) }); }
export function clearDone() { try { localStorage.removeItem(DONE_KEY); } catch (_) {} }

const celebrated = (user) => (read(CELEBRATED_KEY) || {})[user];
export function markCelebrated(user, day) { write(CELEBRATED_KEY, { ...(read(CELEBRATED_KEY) || {}), [user]: day }); }
// 迟到的庆祝：昨天达成、而且本设备没有为昨天庆祝过。记录的是最近一次庆祝的日期（ISO 字符串可直接比较）：
// 昨天当场点"今天吃完了"庆祝过的，或今天已经庆祝过（迟到的庆祝之后又点了"今天吃完了"）的，都不再重复
export function needLateCelebration(user, yesterday, streak) {
  const last = celebrated(user);
  return !!streak?.yesterday_met && !(last && last >= yesterday);
}

// today_met：今天点了"今天吃完了"且缺口够
export function todayMet(en, done) {
  return done && en.deficit_today != null && en.deficit_today >= en.target_deficit;
}

function message(n, best, current, met, isToday, gap) {
  if (!isToday) return current > 0 ? `截至前一天已连续达成 ${current} 天` : "这天之前没有连续达成";
  if (gap != null) return `今天差 ${Math.round(gap).toLocaleString()}，明天继续 💪`;  // 点了"今天吃完了"但缺口不够
  const next = MILES.find((m) => m > n);
  if (n === 0) return best > 0 ? `上次连续 ${best} 天，已经证明你做得到。今天达成就重新开始 💪` : "今天达成就是第 1 天";
  if (met && MILES.includes(n)) return `连续 ${n} 天达成！解锁新徽章 🏅`;
  if (met) return next ? `今天也做到了，再坚持 ${next - n} 天解锁「${next} 天」徽章` : "今天也做到了，继续保持！";
  return `今天达成就是连续第 ${current + 1} 天，加油！`;
}

const WD = ["一", "二", "三", "四", "五", "六", "日"];
/**
 * week：本周一到周日 7 项 {day, status}，status 取月历接口的值（met/near/missed/incomplete/no_data/today/future）
 * 或 null（还没加载）
 */
function weekDots(week, met) {
  if (!week) return "";
  return `<div class="sk-week">${week.map((w, i) => {
    const s = w.status;
    const cls = s === "today" ? `today${met ? " ok" : ""}` : s === "met" ? "ok" : s === "near" || s === "missed" ? "miss" : s === "future" ? "future" : "none";
    const icon = s === "met" || (s === "today" && met) ? "✓" : s === "near" || s === "missed" ? "·" : s === "today" ? "今" : "";
    return `<div>${WD[i]}<span class="sk-dot ${cls}">${icon}</span></div>`;
  }).join("")}</div>`;
}

/** opts：{isToday, met（today_met）, week, pop（刚达成，火焰动一下）, gap（点了"今天吃完了"但缺口不够时差多少）} */
export function streakCard(streak, { isToday, met, week, pop = false, gap = null }) {
  const current = streak.current || 0, best = streak.best || 0;
  const n = current + (isToday && met ? 1 : 0);
  const next = MILES.find((m) => m > n), prev = [...MILES].reverse().find((m) => m <= n) || 0;
  const prog = next ? (n - prev) / (next - prev) : 1;
  const badges = MILES.map((m) => `<div class="sk-badge ${n >= m ? "got" : ""}"><b>${BADGE[m]}</b>${m} 天</div>`).join("");
  return `<section class="card sk" id="d-streak">
    <h2>连续达成 <span class="reason">历史最长 ${Math.max(best, n)} 天</span></h2>
    <div class="sk-top">
      <div class="sk-flame ${n === 0 ? "cold" : ""} ${pop ? "pop" : ""}">🔥</div>
      <div><div class="sk-num num" data-streak-days>${n}<span>天</span></div><div class="reason sk-msg">${message(n, best, current, met, isToday, gap)}</div></div>
    </div>
    ${weekDots(week, isToday && met)}
    <div class="reason sk-mile">${next ? `距离「${next} 天」徽章还有 ${next - n} 天` : "四个徽章都已点亮"}<div class="meter sk-bar"><i style="width:${prog * 100}%"></i></div></div>
    <div class="sk-badges">${badges}</div>
  </section>`;
}

// 撒花（整页，一次）
const COLORS = ["#e8772e", "#f2b33d", "#2e9a5b", "#1f6f8b", "#d1493f"];
export function confetti(count = 60) {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const box = document.createElement("div");
  box.className = "page-confetti";
  box.innerHTML = Array.from({ length: count }, () =>
    `<i style="left:${Math.random() * 100}%;background:${COLORS[Math.floor(Math.random() * COLORS.length)]};animation-delay:${Math.random() * 0.5}s"></i>`).join("");
  document.body.appendChild(box);
  setTimeout(() => box.remove(), 2800);
}

// 迟到的庆祝：顶部提示 + 撒花
export function lateCelebration(current) {
  const t = document.createElement("div");
  t.className = "toast sk-toast";
  t.setAttribute("role", "status");
  t.innerHTML = `<span>🔥 昨天也达成了！连续 ${current} 天</span><button type="button" aria-label="关闭">×</button>`;
  t.querySelector("button").onclick = () => t.remove();
  document.body.appendChild(t);
  confetti();
  setTimeout(() => t.remove(), 4500);
}
