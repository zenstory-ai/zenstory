# Agent Note: 工作台内联 SVG favicon、字体版本化长缓存与版本检查节流

Status: implemented

关联：延续 [静态文件缓存头与 README logo](2026-10-29-cdn-request-caching.md) 与 [根图标与按语言加载](2026-11-03-cdn-favicon-language-bundles.md)。

## Problem

2026-12-27 Vercel Hobby 团队近 30 天滚动 CDN 请求数升至 788,466 / 1,000,000（79%），其中 `ergou-ai`（`app.zenstory.ai`）占 38%。12 小时抽样（600 条）显示 97% 为真实用户 200 请求，但仍存在三类可零业务影响消减的非业务静态请求：

1. `/favicon.svg` 占 4%，当前 `max-age=3600`，浏览器每次回访仍重新校验。
2. 4 个自托管 Latin `.woff2` 字体各占约 2%，URL 未带内容哈希，只能按周缓存（`max-age=604800`）。
3. `/version.json` 占 4%，自动更新检查间隔为 30 分钟（`CHECK_INTERVAL_MS = 30 * 60_000`）。

## Decision

1. **内联 SVG favicon**（`apps/web/index.html`）：将 587 字节的 `public/favicon.svg` 以 URL 编码的 `data:image/svg+xml` 写入 `<link rel="icon">`，常规浏览不再发出 `/favicon.svg` 请求。磁盘继续保留 `public/favicon.svg` 与 `public/favicon.ico` 供旧客户端直接探测，并将未带版本参数的 `/favicon.svg` 与 `/favicon.ico` 统一设为 `public, max-age=604800`（不标 `immutable`）。
2. **自托管字体版本化 + 按 `?v=` 启用一年 `immutable`**（`apps/web/src/styles/tokens.css`、`apps/web/scripts/build-site-layout.mjs`、`apps/web/vercel.json`）：
   - `tokens.css` 的 4 条 `@font-face` URL 追加各 `.woff2` 文件的 10 位 SHA-256 查询参数 `?v=<hash>`；`selfHostedFonts.test.ts` 校验每个 `?v=` 与磁盘字体二进制 SHA-256 一致，防止后续更换字体漏改版本号。
   - `vercel.json` 保留未带 `?v=` 的 `/fonts/*`（7 天）与 `/brand/*`（1 小时）回退规则，并在其后追加带 `has: [{ type: 'query', key: 'v' }]` 的 `public, max-age=31536000, immutable` 规则。
3. **版本检查间隔延长至 60 分钟**（`apps/web/src/lib/appUpdate.ts`）：将成功检查后的节流间隔从 30 分钟调整为 60 分钟；失败重试 1 分钟间隔、显式检查以及旧 chunk 加载失败时的 `chunkRecovery` 即时恢复流程均保持不变。不改动 HTML 缓存策略，也不改动任何业务 API 逻辑。

## Alternatives considered

- **仅将 `/fonts/*` 直接改为无版本号 `immutable`**：改动最少，但违反 `site-layout.test.mjs` 的既有安全约束，未来替换字体子集会导致浏览器长期锁死旧字体。
- **彻底移除 `/version.json` 轮询，改由 API 响应头下发前端版本**：可将 `/version.json` 降为零，但引入前后端版本耦合且违背本次不动业务逻辑的边界，留待后续评估。
- **保留 `<link rel="icon" href="/favicon.svg?v=...">` 而不内联**：回访同样可命中浏览器缓存，但首次访问与无状态客户端仍会产生 1 次请求；587 字节内联 data URI 体积可忽略且首访即零请求。

## Consequences

- **收益**：`app.zenstory.ai` 消除常规浏览器的 `/favicon.svg` 请求，4 个字体文件升级为内容哈希 1 年不可变缓存，`/version.json` 自动轮询请求量减半，且不改变任何业务交互与 HTML 缓存策略。
- **代价**：非紧急发版提示最晚约 60 分钟才在已打开标签页出现（点击失效 chunk 仍由 `chunkRecovery` 即时兜底）；替换 `public/fonts/*.woff2` 时需同步更新 `tokens.css` 中的 `?v=` 哈希（由单测强制兜底）。
