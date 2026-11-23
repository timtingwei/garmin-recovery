// 拍照识别（docs/specs/food-photo.md「PR B」，设计稿 ② 拍照 / ③ 识别结果）。
// 照片只在内存里：压缩后发给服务器识别，离开流程即丢弃，不保存。
import { esc } from "../util.js";
import { MEAL_NAMES } from "./food.js";

export const MAX_PHOTOS = 4;
export const SIZES = [["小", 0.7], ["中", 1], ["大", 1.3]];
export const SHARES = [["全部", 1], ["½", 1 / 2], ["⅓", 1 / 3], ["¼", 1 / 4]];
const SHARE_TEXT = { 0.5: "½", [1 / 3]: "⅓", 0.25: "¼" };
export const PHOTO_ERR = {
  vision_failed: "识别失败，可以重试，或返回手动添加",
  vision_unavailable: "拍照识别没有开启",
  rate_limited: "今天的识别次数已用完（每人每天 40 次），请手动添加",
  invalid_image: "照片格式不支持，请换一张",
  too_many_images: `一次最多 ${MAX_PHOTOS} 张照片`,
  invalid_hint: "补充说明最多 100 个字",
};

export const newFlow = () => ({ step: "capture", images: [], hint: "", items: [], err: "", saveCombo: false, slow: false });

// 识别结果 → 可编辑的条目
export const toItem = (x) => ({
  name: x.name, portion: x.portion || "", grams: x.grams, per100: x.kcal_per_100g,
  confidence: x.confidence, shared: !!x.shared, hard: !!x.hard_to_estimate, size: 1, share: 1, manualKcal: null,
});
export const blankItem = () => ({ name: "", portion: "", grams: null, per100: null, confidence: "high", shared: false, hard: false, size: 1, share: 1, manualKcal: null, custom: true });

// 一样食物的最终热量：手动改过就用手动值，否则 克数 × 每100克 × 份量 × 我吃了的比例
export function itemKcal(it) {
  if (it.manualKcal != null) return it.manualKcal;
  if (it.grams == null || it.per100 == null) return 0;
  return Math.round((it.grams * it.per100) / 100 * it.size * it.share);
}
export const totalKcal = (items) => items.reduce((s, it) => s + itemKcal(it), 0);
// 记录用的名字：合餐的菜写上吃了多少（例如"宫保鸡丁（⅓ 盘）"）
export const logName = (it) => (it.share < 1 ? `${it.name}（${SHARE_TEXT[it.share] || ""} 盘）` : it.name).slice(0, 80);

// 把一张照片压缩成最长边 1024 px 的 JPEG（data URL）
export function compress(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file), img = new Image();
    img.onload = () => {
      const k = Math.min(1, 1024 / Math.max(img.naturalWidth, img.naturalHeight));
      const c = document.createElement("canvas");
      c.width = Math.round(img.naturalWidth * k); c.height = Math.round(img.naturalHeight * k);
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      URL.revokeObjectURL(url);
      resolve(c.toDataURL("image/jpeg", 0.85));
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("invalid_image")); };
    img.src = url;
  });
}

const seg = (opts, cur, attr, i, off) => `<div class="seg mini" role="group">${opts.map(([t, v]) => `<button type="button" data-${attr}="${i}:${v}" aria-pressed="${Math.abs(cur - v) < 1e-9}" ${off ? "disabled" : ""}>${t}</button>`).join("")}</div>`;

function captureView(flow, meal) {
  const n = flow.images.length;
  const thumbs = flow.images.map((src, i) => `<div class="thumb"><img src="${src}" alt="照片 ${i + 1}"><button type="button" class="thumb-x" data-photo-del="${i}" aria-label="删除照片 ${i + 1}">×</button></div>`).join("");
  const more = n < MAX_PHOTOS ? `
    <label class="tile">再拍一张<input type="file" accept="image/*" capture="environment" data-photo-file hidden></label>
    <label class="tile ghost">从相册选<input type="file" accept="image/*" multiple data-photo-file hidden></label>` : "";
  return `
  <div class="page-head"><button type="button" class="more back-btn" data-photo-close>× 关闭</button><h1>拍照记录</h1></div>
  <div class="grid food">
    <section class="card">
      <div class="seg" role="group" aria-label="餐别">${Object.entries(MEAL_NAMES).map(([m, t]) => `<button type="button" data-meal="${m}" aria-pressed="${meal === m}">${t}</button>`).join("")}</div>
      <div class="thumbs">${thumbs}${more}</div>
      <p class="reason">菜分开放的可以多拍几张，最多 ${MAX_PHOTOS} 张</p>
      <label class="add-form hint-label">补充一句（可选）
        <input id="photoHint" maxlength="100" placeholder="有没有被挡住的、放了油或酱的？例如：馒头只吃了一半" value="${esc(flow.hint)}">
      </label>
      <div class="err">${esc(flow.err)}</div>
      <button type="button" class="primary wide" data-photo-go ${n ? "" : "disabled"}>${n ? `识别 ${n} 张照片` : "先拍一张照片"}</button>
      <p class="reason center">照片只用于识别，识别后不保存</p>
    </section>
  </div>`;
}

function loadingView(flow) {
  return `<div class="page-head"><h1>拍照记录</h1></div>
  <div class="empty"><p class="advice">识别中…</p><p class="reason">${flow.slow ? "模型较忙，请再稍等一下（最多 1 分钟）" : "通常需要 5–15 秒"}</p></div>`;
}

function resultView(flow, meal) {
  const locked = flow.saving || flow.items.some((it) => it.saved);
  const cards = flow.items.map((it, i) => {
    const kcal = itemKcal(it), saved = !!it.saved, edited = it.manualKcal != null || saved;
    const warn = it.confidence === "low" && !it.custom;
    return `<section class="card photo-item ${warn ? "unsure" : ""}">
      <div class="row">
        <input class="name-in" data-photo-name="${i}" value="${esc(it.name)}" placeholder="食物名" maxlength="80" aria-label="食物名" ${saved ? "disabled" : ""}>
        <span class="kcal-in"><input type="number" inputmode="numeric" min="0" max="5000" data-photo-kcal="${i}" value="${kcal}" aria-label="热量" ${saved ? "disabled" : ""}> kcal</span>
        ${saved ? '<span class="pill good">已记录</span>' : `<button type="button" class="x" data-photo-remove="${i}" aria-label="删掉这一样">×</button>`}
      </div>
      ${warn ? '<span class="pill warn">不确定，请确认</span>' : ""}
      ${it.hard ? '<p class="reason">这类食物照片很难估，建议称重</p>' : ""}
      ${it.custom ? "" : `
      <div class="row opt"><span class="k">份量</span>${seg(SIZES, it.size, "photo-size", i, edited)}<span class="act-meta">${esc(it.portion)}${it.grams ? ` · 约 ${Math.round(it.grams * it.size)} g` : ""}</span></div>
      ${it.shared ? `<div class="row opt"><span class="k">我吃了</span>${seg(SHARES, it.share, "photo-share", i, edited)}<span class="act-meta">整盘约 ${Math.round((it.grams * it.per100) / 100 * it.size)}</span></div>` : ""}
      ${saved ? '<p class="act-meta">已记录，要修改请回到饮食页点这一条</p>' : edited ? '<p class="act-meta">已手动修改热量，份量按钮不再生效</p>' : ""}`}
    </section>`;
  }).join("");
  return `
  <div class="page-head"><button type="button" class="more back-btn" data-photo-back ${locked ? "disabled" : ""}>‹ 重拍</button><h1>${MEAL_NAMES[meal]} · 识别结果</h1></div>
  <p class="reason">份量不对点"小 / 中 / 大"；一盘菜大家一起吃的，选"我吃了多少"；热量也可以直接改。</p>
  <div class="grid food">
    ${cards || '<section class="card"><p class="reason">没有识别出食物，可以点"漏了一样"手动添加</p></section>'}
    <section class="card">
      <button type="button" class="chip add-chip" data-photo-add ${locked ? "disabled" : ""}>+ 漏了一样</button>
      <div class="row total-row"><span>合计</span><span><span class="big" id="photoTotal">${totalKcal(flow.items).toLocaleString()}</span> kcal</span></div>
      <label class="check"><input type="checkbox" id="photoCombo" ${flow.saveCombo ? "checked" : ""}> 存为常用组合，下次一键记录</label>
      <div class="err">${esc(flow.err)}</div>
      <button type="button" class="primary wide" data-photo-save ${flow.items.length && !flow.saving ? "" : "disabled"}>${flow.saving ? "保存中…" : `全部记录到${MEAL_NAMES[meal]}`}</button>
    </section>
  </div>`;
}

export function render(state) {
  const flow = state.food.photo, meal = state.food.meal;
  if (flow.step === "loading") return loadingView(flow);
  if (flow.step === "result") return resultView(flow, meal);
  return captureView(flow, meal);
}
