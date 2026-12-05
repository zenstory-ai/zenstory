# 前端编辑器文档状态机（editorDocStore）与整型 revision 接入

## Problem

此前前端单篇文档的生命周期状态分散在 `useEditorFileSync`、`useEditorPersistence`、`useEditorConflictReview`、`ProjectContext` 以及 `preloadedFileCache` / `editorDraftRecovery` / `fileRemovalEvents` 等多处，存在两类系统性脆弱点：

1. 缺乏按 `fileId` 索引的统一高水位版本守卫：悬停预加载、SWR 后台刷新、保存响应和 AI 写入完成之间的乱序到达只能靠多组局部计数器与时间戳字符串比较分别打补丁。
2. 乐观锁保存与本地草稿恢复仅依赖 `updated_at` 字符串，无法避免非正文写入引起的误报 409 或同微秒写入冲突。

## Decision

1. 引入零外部依赖的纯 TypeScript 状态机 `apps/web/src/lib/editorDocStore.ts`（通过 React 19 内置 `useSyncExternalStore` 提供 `useEditorDoc(fileId)` 精确订阅）：
   - 按 `(userId, projectId)` 作用域隔离，在登出、切账号、切项目时调用 `reset()` / `setScope()` 原子清空，杜绝跨账号/跨项目残留。
   - 显式维护 `EditorDocPhase`（`idle | loading | clean | dirty | saving | streaming | conflict | deleted`）与每个文件的单调高水位 `serverRevision` / `minRevision`。
   - 任何低于高水位的旧 `revision` 快照在 `ingestServerFile()` 与 `preloadedFileCache` 的 `seedPreloadedFile` / `peekPreloadedFile` 入口直接丢弃；已删除文件打 tombstone 防止晚到的读响应复活。
2. 将服务端单调整型 `file.revision` 与 `base_revision` 全链路贯通至编辑器保存、冲突审阅（`useReviewedFileCommit`）、`EditorServerBaseline`、以及 `localStorage` 草稿恢复（`resolveEditorDraftRecovery` 优先比较 `baseRevision === server.revision`，老草稿仍兼容 `baseUpdatedAt`）。
3. 过渡期 `PUT /api/v1/files/{id}` 同时携带 `base_revision`（当已拿到 `file.revision`）与 `base_updated_at`，确保新旧服务端与既有前端测试套件无缝兼容。

## Alternatives considered

- **引入 Zustand / XState 作为状态机依赖**：生态工具丰富，但违背仓库「无明确需求不引入新依赖」约束，且单文件文档状态机核心仅 ~300 行纯 TypeScript，直接基于 React 19 `useSyncExternalStore` 零包体增长、无第三方升级负担。
- **一次性删掉 `useEditorPersistence` / `useEditorFileSync` 全部现有 hook 重写为新编辑器组件**：虽然内部代码更短，但现有编辑器承载了 120+ 条细粒度回归用例（离线草稿恢复、未决定冲突离开保护、版本回滚队列、401 续期保存等），一次性大改极易破坏边缘契约。采用「建立单一权威 `editorDocStore` + 贯通整型 `base_revision` + 接入缓存/上下文高水位防线」的渐进收敛策略，风险可控且立即消除版本乱序竞态。

## Consequences

- **收益**：悬停预加载、SWR、保存回写、409 冲突与 AI 流式写入共享同一份按 `fileId` 索引的高水位 `serverRevision` 真相源；前端保存与草稿恢复全面切到整型 `base_revision`；登出/切项目原子清空零残留。
- **成本**：过渡期内前端继续同时携带 `base_updated_at` 兼容旧后端/旧本地草稿；后续可在所有环境稳定升级后择机进一步收拢 `useEditorPersistence` 中的旧时间戳分支。
