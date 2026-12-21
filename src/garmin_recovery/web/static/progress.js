// 减重进度卡片的补充行（今日页与趋势页共用，docs/specs/weight-fix.md 5）
// wp：weight_progress（或趋势页 eta 的 progress）

// 主数字下方：按最近称重速度的参照；weight_eta_days 为 null 时不显示
export function weightEtaLine(wp) {
  if (!wp || wp.weight_eta_days == null) return "";
  return `<p class="reason">按最近称重速度：约 ${wp.weight_eta_days} 天（前几周含较多水分，通常偏快）</p>`;
}

// 基础代谢两种口径相差 ≥ 15% 时提示检查 Garmin 资料
export function bmrGapTip(wp) {
  if (!wp || wp.bmr_gap_pct == null) return "";
  if (Math.abs(wp.bmr_gap_pct) >= 15) {
    return `<p class="reason warn">Garmin 估算的基础代谢和公式相差 ${Math.abs(wp.bmr_gap_pct)}%，请检查 Garmin Connect 个人资料里的体重、身高是否正确</p>`;
  }
  return "";
}
