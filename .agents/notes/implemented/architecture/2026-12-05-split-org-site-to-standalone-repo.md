# 将官网（zenstory.ai）拆出为独立私有仓库与独立 Vercel 项目

## Problem

`zenstory.ai`（纯静态 HTML 官网，含 482×2 官网页、24 篇静态工作台文档、法律页、~8 MB 内容 JSON 与演示媒体、IndexNow 端点）与 `app.zenstory.ai`（React + Vite 创作工作台）长期耦合在同一个 `apps/web` 目录与同一个 Vercel 项目（`ergou-ai`）中：

1. 每次修改工作台前端都要重跑 990 页静态 HTML 生成与官网 Playwright 套件；修改官网文案也要触发工作台 Vite 全量打包和 CI 门禁。
2. 同一份 `vercel.json` 与 `build-site-layout.mjs` 必须用 `_app/`、`_site/`、`org-home/` 路径搬运和复杂的 host 条件重写来避免根文件遮蔽。
3. 官网内容文件（~9.5 MB）与工作台源码混在一起，拖慢主仓克隆、构建与测试反馈。

## Decision

1. 将 `zenstory.ai` 官网完整拆出至独立私有仓库 `worldwonderer/zenstory-site`，绑定独立 Vercel 项目 `zenstory-site`（`prj_A3spQQSPPtOEZHD5Jp9ZZfQMTpDr`），纯 Node 静态构建（零 Vite/React 依赖，11 秒完成 990 URL 构建）。
2. 先在 `geo-preview.zenstory.ai` 完成全量路由/重定向/noindex/404 验收，再将 `zenstory.ai`、`www.zenstory.ai`、`geo-preview.zenstory.ai` 从 `ergou-ai` 无缝切至 `zenstory-site` 并更新 `api/indexnow-key.js` 的 `OFFICIAL_PROJECT_ID`，线上实测（含 `GEO_DOMAIN_MODE=production` 全套 Playwright 冒烟）全部通过。
3. 在 `zenstory` 主仓删除已迁出的官网内容 JSON、静态生成器、官网静态资源、IndexNow 端点及官网单测/E2E，将 `apps/web/scripts/build-site-layout.mjs` 与 `apps/web/vercel.json` 精简为纯 `app.zenstory.ai` / `app-preview.zenstory.ai` 契约，保留 `content/site-routing.json`、`SiteBoundary`、`SEOProvider`、`/docs` 与法律页 React 阅读器，以及生产 `/api` 回退排除列表（`apiFallbackExcludedPaths`）。

## Alternatives considered

- **继续留在 monorepo 内部拆成 `apps/site` 包**：可共享 `docs/*.md` 与 `privacy.json`，但官网内容仍占公开主仓体积且受主仓分支/CI 策略牵制；用户明确要求官网源码单独放入 private 仓库。
- **使用组织私有仓 `zenstory-ai/zenstory-site`**：Vercel Hobby 计划不支持绑定 GitHub 组织下的私有仓库（409 限制），因此采用个人私有仓 `worldwonderer/zenstory-site` 直连 Vercel 原生 Git 自动部署。

## Consequences

- **收益**：官网与工作台彻底解耦，各自独立构建与发布（官网 Vercel 构建 ~11 秒）；主仓删除 ~9.5 MB 官网内容与 45 项官网浏览器测试，`apps/web/vercel.json` 不再维护双宿主遮蔽规则。
- **成本**：工作台文档（`apps/web/docs/**`、`src/data/docsNavigation.ts`）与法律文案（`public/locales/{en,zh}/privacy.json`）变更后需同步镜像至 `worldwonderer/zenstory-site` 以刷新 `zenstory.ai` 静态 SEO 副本。
