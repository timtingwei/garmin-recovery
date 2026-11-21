# ADR-004：Web 技术栈——FastAPI JSON API + 无构建步骤的原生 JS 前端

- 日期：2026-11-21
- 状态：提议（随 web 规格一起审核）

## 背景
界面样稿已确认（docs/design/ui-mockup.html）：5 个页面、两种风格、手机和电脑两种排版，
图表用手写 SVG，没有依赖任何前端库。使用者只有一个家庭的几个人，部署在自己的服务器上。
开发主要由 AI 完成，测试以 pytest 为主。

## 选项
1. **FastAPI JSON API + 原生 JS 前端（ES modules，无构建步骤）**
   - 优点：样稿的代码可以直接演进成正式前端；不需要 Node 工具链；部署只有一个 Python 进程；
     后端逻辑全部可以用 pytest + FastAPI TestClient 测试
   - 缺点：页面多了以后，手写 DOM 渲染的代码组织要靠约定；前端没有类型检查
2. **FastAPI JSON API + React/Vue（Vite 构建）**
   - 优点：组件化、生态成熟
   - 缺点：多一套 Node 工具链和构建步骤；样稿要重写；对几个人用的小应用来说过重
3. **服务端渲染（Jinja2 + htmx）**
   - 优点：几乎不写前端 JS
   - 缺点：图表和页面内交互（切换图表、时间范围、风格）仍然要写 JS；样稿要拆成模板重写

## 决定
选方案 1。
- 后端：FastAPI + uvicorn，只提供 `/api/*` 的 JSON 接口，同时托管 `web/static/` 下的前端文件
- 前端：原生 JS（ES modules），按页面拆文件；图表沿用样稿里的 SVG 函数；样式沿用样稿的 CSS token
- 登录：自己实现的会话（数据库里的随机 token + HttpOnly cookie），密码用 argon2 哈希
- PWA：manifest + 只缓存静态外壳的 service worker（离线时显示"无法连接"，不缓存健康数据）

## 新增依赖
`fastapi`、`uvicorn[standard]`、`argon2-cffi`；测试用 `httpx`（FastAPI TestClient 需要）。

## 后果
- 前端代码约定写进 web 规格：每个页面一个模块，导出 `render(state, data)`；API 调用集中在 `api.js`
- 如果以后页面复杂到难以维护，可以只替换前端，API 不变
