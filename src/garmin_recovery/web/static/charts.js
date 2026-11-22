// SVG 图表（沿用样稿）。颜色从 CSS token 读取，切换风格后重新渲染即可。
export const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const W = 640, H = 230, P = { l: 38, r: 12, t: 12, b: 26 };
const md = (iso) => { const [, m, d] = iso.split("-"); return `${+m}/${+d}`; };
const xAt = (i, n) => P.l + (W - P.l - P.r) * ((i + 0.5) / n);
const yAt = (v, min, max) => P.t + (H - P.t - P.b) * (1 - (v - min) / (max - min));
const svg = (inner) => `<svg viewBox="0 0 ${W} ${H}" role="img">${inner}</svg>`;
const attr = (s) => String(s).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
// 每天一列透明的感应区，悬停或点按显示提示（折线图不必精确指到点上）
function hits(points, tip) {
  const n = points.length, cw = (W - P.l - P.r) / n;
  return points.map((p, i) => `<rect class="hit" x="${P.l + cw * i}" y="${P.t}" width="${cw}" height="${H - P.t - P.b}" fill="transparent" data-tip="${attr(`${md(p.day)}　${p.value == null ? "无数据" : tip(p.value, p)}`)}"/>`).join("");
}
const defaultTip = (v) => String(Math.round(v * 10) / 10);

function axis(min, max, ticks, fmt = (v) => v) {
  return ticks.map((v) => {
    const y = yAt(v, min, max);
    return `<line x1="${P.l}" x2="${W - P.r}" y1="${y}" y2="${y}" stroke="${css("--line")}" stroke-width="1"/>` +
      `<text x="${P.l - 6}" y="${y + 4}" text-anchor="end">${fmt(v)}</text>`;
  }).join("");
}
function xLabels(points) {
  const n = points.length, step = Math.ceil(n / 7);
  return points.map((p, i) => ((n - 1 - i) % step === 0)
    ? `<text x="${xAt(i, n)}" y="${H - 6}" text-anchor="middle">${md(p.day)}</text>` : "").join("");
}
export function niceRange(values, pad = 0.1, floor = null) {
  const vs = values.filter((v) => v != null);
  if (!vs.length) return [0, 1];
  let lo = Math.min(...vs), hi = Math.max(...vs);
  const span = Math.max(hi - lo, 1);
  lo = Math.floor(lo - span * pad); hi = Math.ceil(hi + span * pad);
  if (floor != null) lo = Math.max(floor, lo);
  return [lo, hi];
}
export function ticksFor(min, max, n = 4) {
  const step = Math.max(1, Math.round((max - min) / n));
  const out = []; for (let v = min; v <= max; v += step) out.push(v); return out;
}
export function bars(points, min, max, ticks, color, fmt, tip = defaultTip) {
  const n = points.length, bw = Math.max(2, (W - P.l - P.r) / n * 0.62);
  let s = axis(min, max, ticks, fmt);
  points.forEach((p, i) => {
    if (p.value == null) return;
    const v = Math.max(min, Math.min(max, p.value)), y = yAt(v, min, max);
    const c = typeof color === "function" ? color(p.value, p) : color;
    s += `<rect x="${xAt(i, n) - bw / 2}" y="${y}" width="${bw}" height="${yAt(min, min, max) - y}" rx="${Math.min(3, bw / 2)}" fill="${c}"/>`;
  });
  return svg(s + xLabels(points) + hits(points, tip));
}
export function line(points, min, max, ticks, band, tip = defaultTip) {
  const n = points.length;
  let s = axis(min, max, ticks);
  if (band) {
    const [lo, hi] = band;
    s += `<rect x="${P.l}" y="${yAt(hi, min, max)}" width="${W - P.l - P.r}" height="${yAt(lo, min, max) - yAt(hi, min, max)}" fill="${css("--accent-soft")}" opacity=".8"/>`;
    s += `<text x="${W - P.r - 4}" y="${yAt(hi, min, max) - 4}" text-anchor="end">基线 ${Math.round(lo)}–${Math.round(hi)}</text>`;
  }
  // 缺失的天断开折线
  let seg = [];
  const flush = () => { if (seg.length > 1) s += `<polyline points="${seg.join(" ")}" fill="none" stroke="${css("--accent")}" stroke-width="2.2" stroke-linejoin="round"/>`; seg = []; };
  points.forEach((p, i) => { if (p.value == null) flush(); else seg.push(`${xAt(i, n)},${yAt(p.value, min, max)}`); });
  flush();
  points.forEach((p, i) => {
    if (p.value != null) s += `<circle cx="${xAt(i, n)}" cy="${yAt(p.value, min, max)}" r="${n > 40 ? 1.8 : 3}" fill="${css("--accent")}"/>`;
  });
  return svg(s + xLabels(points) + hits(points, tip));
}

// 热量：消耗（宽、浅色）与摄入（窄、主色）叠在一起；7 天视图在柱顶标出缺口
export function kcal(points) {
  const n = points.length, min = 0;
  const top = Math.max(3000, ...points.map((p) => Math.max(p.burn || 0, p.intake || 0)));
  const max = Math.ceil(top / 500) * 500, cw = (W - P.l - P.r) / n;
  let s = axis(min, max, ticksFor(0, max / 1000, 3).map((v) => v * 1000), (v) => (v ? v / 1000 + "k" : 0));
  points.forEach((p, i) => {
    const cx = xAt(i, n), bw = Math.max(2, cw * 0.7);
    if (p.burn != null) s += `<rect x="${cx - bw / 2}" y="${yAt(p.burn, min, max)}" width="${bw}" height="${yAt(0, min, max) - yAt(p.burn, min, max)}" rx="2" fill="${css("--burn")}"/>`;
    if (p.intake != null) {
      const iw = Math.max(1.5, bw * 0.45);
      s += `<rect x="${cx - iw / 2}" y="${yAt(p.intake, min, max)}" width="${iw}" height="${yAt(0, min, max) - yAt(p.intake, min, max)}" rx="1.5" fill="${css("--intake")}" opacity="${p.complete ? 1 : 0.45}"/>`;
    }
    if (n <= 7 && p.value != null && p.burn != null) s += `<text x="${cx}" y="${yAt(p.burn, min, max) - 5}" text-anchor="middle">${Math.round(p.value)}</text>`;
  });
  const tip = (_v, p) => `摄入 ${p.intake == null ? "—" : Math.round(p.intake)} · 消耗 ${p.burn ?? "—"}${p.value != null ? ` · 缺口 ${Math.round(p.value)}` : p.complete === false && p.intake != null ? " · 未计入" : ""}`;
  const pts = points.map((p) => ({ ...p, value: p.intake ?? p.burn }));
  return svg(s + xLabels(points) + hits(pts.map((p, i) => ({ ...p, intake: points[i].intake, value2: points[i].value })), (v, p) => tip(v, { ...p, value: p.value2 })));
}
// 体重：每次称重画点，趋势画线
export function weight(points) {
  const n = points.length, vals = points.flatMap((p) => [p.value, p.trend]).filter((v) => v != null);
  if (!vals.length) return '<div class="empty">还没有体重记录</div>';
  const lo = Math.floor(Math.min(...vals) - 0.5), hi = Math.ceil(Math.max(...vals) + 0.5);
  let s = axis(lo, hi, ticksFor(lo, hi), (v) => v.toFixed(0));
  points.forEach((p, i) => { if (p.value != null) s += `<circle cx="${xAt(i, n)}" cy="${yAt(p.value, lo, hi)}" r="${n > 40 ? 2 : 3.2}" fill="${css("--muted")}" opacity=".6"/>`; });
  const tr = points.map((p, i) => (p.trend == null ? null : `${xAt(i, n)},${yAt(p.trend, lo, hi)}`)).filter(Boolean);
  if (tr.length > 1) s += `<polyline points="${tr.join(" ")}" fill="none" stroke="${css("--accent")}" stroke-width="2.5"/>`;
  const pts = points.map((p) => ({ ...p, value: p.value ?? p.trend }));
  return svg(s + xLabels(points) + hits(pts.map((p, i) => ({ ...p, raw: points[i].value })), (_v, p) => `体重 ${p.raw == null ? "—" : p.raw.toFixed(1) + " kg"} · 趋势 ${p.trend == null ? "—" : p.trend.toFixed(1)} kg`));
}
