# 文件单调整型乐观锁（file.revision）

## Problem

编辑器与 Agent API 此前使用 `file.updated_at`（时间戳字符串）作为 `PUT /api/v1/files/{id}` 的乐观锁令牌（`base_updated_at`）。时间戳令牌存在三类结构性缺陷：

1. 依赖时钟单调性与 `advance_timestamp()` 手工补丁，遇到时钟回拨、毫秒/微秒截断或跨序列化层时区格式差异时，必须到处做 `normalize_datetime_to_utc` 比较。
2. 侧边栏排序（`reorder_files`）、文件夹移动或仅刷新 `word_count` 元数据都会更新 `updated_at`，容易与正文编辑产生无意义的 409 冲突。
3. 前端缓存（悬停预加载、SWR、编辑器本地快照、409 回带）缺少可严格比较大小的整型版本号，只能靠多套模块级 `epoch` 计数器分别打补丁。

## Decision

1. 在 `File` 模型与 `file` 表新增不可空的单调整型列 `revision INTEGER NOT NULL DEFAULT 1`（Alembic 迁移 `20261205_000000_add_file_revision.py`；PostgreSQL 11+ 为 O(1) 元数据级即时加列，不重写表）。
2. 在 `File` 的 SQLAlchemy `before_update` 事件监听中统一自增 `revision`：只要一次 flush 实际修改了 `content`、`title` 或 `is_deleted`（且未在同次 flush 显式改写 `revision`），即自动 `revision += 1`。唯一执行软删除的 Core `update(File)`（`agent/core/empty_files.py`）同步写入 `revision=File.revision + 1`；仅改 `order`、`parent_id` 或字数缓存的写入不递增 `revision`。
3. 所有返回文件的接口（`api/files.py` 的 `FileResponse` / `build_project_file_tree` / `projects/{id}/bootstrap`、`api/agent_api.py` 的 `FileResponse` 与 `?fields=revision`、`api/versions.py` 的 `RollbackResponse`）统一输出 `revision`，同步补齐各处 `load_only(...)` 避免懒加载 N+1。
4. `PUT /api/v1/files/{id}` 与 Agent API `PUT /api/v1/agent/files/{id}` 新增 `base_revision: int | None`（`>= 1`）：
   - 请求携带 `base_revision` 时以整型严格相等（`current_revision == base_revision`）为唯一判定，不匹配返回 `409 ERR_RESOURCE_CONFLICT`，`detail` 包含 `reason="stale_write"`、`current_revision`、`base_revision`、`current_updated_at`（Web 端并回带 `current_content`）。
   - 请求未携带 `base_revision` 时保留原有 `base_updated_at` 判定，并在 409 `detail` 中一并返回 `current_revision`，确保旧前端与外部 Agent 客户端平滑过渡。

## Alternatives considered

- **在每个写入服务手动 `file.revision += 1`**：最显式，且一眼可见每次写入是否递增；但后端写入入口分散在 `api/files.py`、`api/agent_api.py`、`api/versions.py`、`services/file_tree_rules.py` 与 `agent/tools/file_ops/*` 等 10 余处，极易漏掉某个 Agent 工具或恢复路径导致静默失步。通过 ORM `before_update` 监听器集中守卫，仅需额外照顾一处 Core `update(File)`，覆盖面最完整。
- **使用 SQLAlchemy `version_id_col`（mapper-level 乐观锁）**：框架会自动在 `UPDATE ... WHERE revision = :old` 中附带版本号；但该机制会在每次 `UPDATE` 时无条件递增版本（包括 `order` 和字数缓存刷新），且与当前「先锁行再读最新正文回带 409 detail」的冲突恢复协议不匹配。保留显式行锁 + `_assert_not_stale_write` 并在 `before_update` 选择性递增，语义更贴合产品需求。
- **直接删除 `base_updated_at`**：协议最干净，但会立刻打断滚动发布期间的旧前端页面和外部调用 Agent API 的脚本。保留 `base_revision` 优先、`base_updated_at` 兜底的双轨期，零破坏切换。

## Consequences

- **收益**：乐观锁彻底脱离时钟、时区与字符串比较；目录重排等非正文变更不再诱发编辑器误报 409；所有文件读取与 409 响应都具备严格全序的整型 `revision`，为前端单一文档状态机提供可靠的高水位守卫。
- **成本**：`file` 表多 4 字节整型列；后续若新增直接走 Core `update(File)` 修改 `content`/`title`/`is_deleted` 的代码路径，需记得显式 `revision=File.revision + 1`。
