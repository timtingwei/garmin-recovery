// 所有请求集中在这里。401 时抛出 AuthError，由 app.js 回到登录页。
export class AuthError extends Error {}

async function req(method, path, body) {
  const r = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail ?? detail; } catch (_) {}
    // 只有会话失效才回登录页；Garmin 密码错误、当前密码错误也是 401，但要留在页面上提示
    if (r.status === 401 && path !== "/api/login" && detail === "not_authenticated") throw new AuthError();
    const e = new Error(typeof detail === "string" ? detail : "请求失败");
    e.status = r.status;
    throw e;
  }
  return r.status === 204 ? null : r.json();
}

export const api = {
  login: (username, password) => req("POST", "/api/login", { username, password }),
  logout: () => req("POST", "/api/logout"),
  me: () => req("GET", "/api/me"),
  settings: (changes) => req("PATCH", "/api/me/settings", changes),
  today: (date) => req("GET", "/api/today" + (date ? `?date=${date}` : "")),
  finishToday: () => req("POST", "/api/today/finish"),  // 只能锁今天，不带日期（deficit-unify 3.1）
  unfinishToday: () => req("DELETE", "/api/today/finish"),
  deficitCalendar: (month) => req("GET", "/api/deficit/calendar" + (month ? `?month=${month}` : "")),
  trends: (metric, days) => req("GET", `/api/trends?metric=${metric}&days=${days}`),
  activities: (before, limit = 30) =>
    req("GET", `/api/activities?limit=${limit}` + (before ? `&before=${encodeURIComponent(before)}` : "")),
  activity: (id) => req("GET", `/api/activities/${encodeURIComponent(id)}`),
  family: () => req("GET", "/api/family/status"),
  syncStatus: () => req("GET", "/api/sync"),
  garmin: () => req("GET", "/api/garmin"),
  garminLogin: (body) => req("POST", "/api/garmin/login", body),
  garminMfa: (login_id, code) => req("POST", "/api/garmin/mfa", { login_id, code }),
  garminTest: () => req("POST", "/api/garmin/test"),
  backfill: (days) => req("POST", "/api/garmin/backfill", { days }),
  backfillStatus: () => req("GET", "/api/garmin/backfill"),
  members: () => req("GET", "/api/family/members"),
  addMember: (body) => req("POST", "/api/family/members", body),
  changePassword: (current_password, new_password) => req("POST", "/api/me/password", { current_password, new_password }),
  syncNow: () => req("POST", "/api/sync"),
  food: (date) => req("GET", "/api/food" + (date ? `?date=${date}` : "")),
  addLog: (body) => req("POST", "/api/food/log", body),
  patchLog: (id, body) => req("PATCH", `/api/food/log/${id}`, body),
  deleteLog: (id) => req("DELETE", `/api/food/log/${id}`),
  setIncomplete: (date, incomplete) => req("PUT", `/api/food/day/${date}`, { incomplete }),
  addItem: (body) => req("POST", "/api/food/items", body),
  deleteItem: (id) => req("DELETE", `/api/food/items/${id}`),
  addCombo: (body) => req("POST", "/api/food/combos", body),
  vision: () => req("GET", "/api/food/vision"),
  recognize: (body) => req("POST", "/api/food/recognize", body),
  logCombo: (id, day, meal) => req("POST", `/api/food/combos/${id}/log`, { day, meal }),
  deleteCombo: (id) => req("DELETE", `/api/food/combos/${id}`),
  addWeight: (weight_kg) => req("POST", "/api/weight", { weight_kg }),
  weights: (days) => req("GET", `/api/weight?days=${days}`),
  patchWeight: (id, body) => req("PATCH", `/api/weight/${id}`, body),
  deleteWeight: (id) => req("DELETE", `/api/weight/${id}`),
  goal: () => req("GET", "/api/goal"),
  setGoal: (body) => req("PUT", "/api/goal", body),
};
