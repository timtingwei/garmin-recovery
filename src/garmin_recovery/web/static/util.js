import { css } from "./charts.js";

export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
export const hm = (h) => h == null ? "—" : `${Math.floor(h)}h${String(Math.round((h % 1) * 60)).padStart(2, "0")}`;
export const fmtMin = (sec) => sec == null ? "—" : `${Math.round(sec / 60)} 分钟`;
export const WK = ["日", "一", "二", "三", "四", "五", "六"];
export const ZONE_CLASS = { green: "good", yellow: "warn", red: "bad" };
export const ZONE_TEXT = { green: "恢复良好", yellow: "一般", red: "需要休息" };
export const REASON = {
  no_hrv: "昨晚没有 HRV 数据（没戴表睡觉或还没同步）",
  baseline_building: "个人基线建立中，需要至少 14 天的 HRV 数据",
  no_hr_samples: "今天还没有心率数据",
  no_resting_hr: "缺少静息心率数据",
  no_max_hr: "缺少最大心率（可以在 Garmin 里设置）",
};
export const TYPE = {
  running: ["跑步", "跑"], treadmill_running: ["跑步机", "跑"], trail_running: ["越野跑", "跑"],
  cycling: ["骑行", "骑"], road_biking: ["公路骑行", "骑"], indoor_cycling: ["室内骑行", "骑"],
  strength_training: ["力量训练", "力"], hiking: ["徒步", "徒"], walking: ["步行", "走"],
  lap_swimming: ["泳池游泳", "游"], open_water_swimming: ["公开水域", "游"], swimming: ["游泳", "游"],
  yoga: ["瑜伽", "瑜"], cardio: ["有氧", "氧"],
  golf: ["高尔夫", "高"], tennis: ["网球", "网"], badminton: ["羽毛球", "羽"], table_tennis: ["乒乓球", "乒"],
  basketball: ["篮球", "篮"], soccer: ["足球", "足"], mountaineering: ["登山", "登"],
  e_bike_fitness: ["电助力骑行", "骑"], e_bike_mountain: ["电助力山地骑行", "骑"], mountain_biking: ["山地骑行", "骑"],
  indoor_rowing: ["划船机", "划"], rowing: ["划船", "划"], elliptical: ["椭圆机", "椭"], stair_climbing: ["爬楼", "爬"],
  hiit: ["HIIT", "H"], pilates: ["普拉提", "普"], skiing: ["滑雪", "滑"], resort_skiing_snowboarding: ["滑雪", "滑"],
  fitness_equipment: ["器械训练", "器"], multi_sport: ["多项运动", "多"], other: ["其他运动", "其"],
};
export const typeName = (t) => {
  const key = (t || "").replace(/_v\d+$/, "");  // tennis_v2 → tennis
  // 不认识的类型来自 Garmin 原始数据：转义后再返回（调用方会直接插入 innerHTML）
  return TYPE[t] || TYPE[key] || [esc(key || "运动"), esc((key || "运")[0].toUpperCase())];
};
export const localTime = (utc) => {
  const d = new Date(utc);
  return { d, md: `${d.getMonth() + 1}/${d.getDate()}`, wk: WK[d.getDay()], hm: `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}` };
};

// 环形图：value / max 决定弧长
export function ring(value, max, color, text) {
  const C = 2 * Math.PI * 54, f = value == null ? 0 : Math.max(0, Math.min(1, value / max));
  return `<div class="ring">
    <svg viewBox="0 0 132 132" aria-hidden="true"><circle cx="66" cy="66" r="54" fill="none" stroke="${css("--surface-2")}" stroke-width="12"/>
    <circle class="arc" cx="66" cy="66" r="54" fill="none" stroke="${color}" stroke-width="12" stroke-linecap="round" stroke-dasharray="${C}" stroke-dashoffset="${C * (1 - f)}" transform="rotate(-90 66 66)"/></svg>
    <div class="val"><b>${text}</b><span></span></div>
  </div>`;
}
export const soon = (what) => `<div class="soon"><b>${what}即将上线</b>饮食记录和减重分析会在下一个版本加入</div>`;
