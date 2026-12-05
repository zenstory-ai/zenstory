# 后端 PostgreSQL-Only 统一与 Sync/Async Session 边界守卫

## Problem

后端长期同时维护 PostgreSQL（生产/Staging）与 SQLite（本地测试与 3 路 `backend-test` CI 分片）两套数据库方言，并存在 `async def` 路由直接注入同步 `Depends(get_session)` 的混用模式，造成三类持续隐患：

1. **双套方言漂移与死代码**：生产 25+ 个文件包含 120+ 处 `is_postgres` / `dialect == "sqlite"` 分支，例如 `services/usage/admin_ux_metrics_service.py`、`admin_stage_latency_service.py`、`admin_growth_service.py`、`admin_usage_service.py` 维护了两套完全不同的统计逻辑（PG 聚合 SQL vs SQLite Python 内存流式回退），CI 跑的却一直是 SQLite 路径，导致 PG 专属 SQL 回归要到合并后或上线前才暴露。
2. **SQLite 兼容补丁污染核心写路径**：`begin_file_creation_savepoint` 手工 `BEGIN`、进程内 `file_write_lock` 条带锁回退、`sqlite_insert` 分支等只为 SQLite 存在的逻辑增加了锁顺序与事务心智负担。
3. **跨线程共享同步 Session 与长占连接池**：部分纯 DB 路由被包成 `async def ... (session = Depends(get_session)): await run_in_threadpool(...)`，不仅比普通 `def` 路由多一次跨线程移交同步 `Session`，在 `await request.body()` 等异步 I/O 期间还会白占 PG 连接池槽位。

## Decision

1. **全面切换 PostgreSQL-Only 运行时与测试基础设施**：
   - `apps/server/database.py` 与 `apps/server/flows/database_session.py` 强制要求 PostgreSQL `DATABASE_URL`，移除 SQLite 引擎分支、WAL pragma 与 SQLite `init_db` 路径，并新增 `database.session_scope()` 供异步路由内的短事务 worker 使用。
   - `.github/workflows/ci.yml` 的 3 路 `backend-test` 分片均挂载 `postgres:15-alpine` 服务容器；`apps/server/tests/conftest.py` 为每个 pytest-xdist worker 自动创建独立 PostgreSQL 数据库，每个用例结束后使用单条 `TRUNCATE TABLE ... RESTART IDENTITY CASCADE`（<2ms）清场并在 worker 退出时 `DROP DATABASE`。
   - 提供 `tests/_pg_test_utils.py`（`isolated_pg_schema_engine` 与 `isolated_pg_database_url`），供独立建表/Alembic 测试在毫秒级隔离 PG Schema 或临时 PG 库上运行。
   - 清理非 Agent 生产代码（`api/files.py`、`api/agent_api.py`、`api/versions.py`、`services/file_tree_rules.py`、`services/features/file_version_service.py`、`services/chat_tool_cards.py`、`services/project_service.py`、`services/quota_service.py`、`services/chat_message_archival.py`、`models/chat_message_ux_summary.py`、`models/entities.py` 及 4 个 Admin 统计服务）中的 SQLite 分支与重复 Python 回退实现。
2. **收紧并固化 Sync/Async Session 边界**：
   - 将纯 DB 包装路由（`api/public_skills.py` 的 `add`/`remove`、`api/skills.py` 的 `batch_update_skills`、`api/auth.py` 的 `get_current_user_info`）改为标准同步 `def` 路由，交由 FastAPI/AnyIO 线程池统一托管依赖与执行；同时让已是同步 `def` 的 `api/chat.py:create_new_session` 直接复用请求级 `session`，消除重复开启第二条 PG 连接。
   - 将 `api/payments.py` 的 `creem_webhook` 与 `api/skills.py` 的 `import_skill` 改为先完成 `await request.body()` / `await file.read()`，再在 `run_in_threadpool` 中开启短生命周期 `database.session_scope()`，不再跨 `await` 持有连接。
   - 新增静态架构门禁测试 `tests/test_api/test_route_session_boundary.py`，禁止任何新增 `async def` 路由注入同步 `Depends(get_session)`，并对少量既有异步 I/O 路由维护只减不增的显式 allowlist。

## Alternatives considered

- **保留 SQLite 单测 + 仅扩大 `backend-integration` 串行 PG 覆盖**：迁移成本略低，但双套 SQL/Python 回退代码必须永久维护，任何新功能仍需同时照顾 SQLite 语义限制（无行锁、无原生 JSONB/LATERAL/GROUPING SETS、弱类型时间与隐式事务）。
- **将全部 386 个同步 `def` 路由重写为 `async def` + `AsyncSession`**：工作量横跨数百个文件与全部 Service/Agent 层，且 SQLModel/psycopg3 同步引擎在 FastAPI AnyIO 线程池下已具备高吞吐与低心智负担；相比之下「普通业务统一同步 `def`，异步 I/O 路由内用短生命周期 `session_scope()`，并用门禁锁死边界」性价比远高于全量异步化。

## Consequences

- **收益**：消除 400+ 行重复 SQLite 回退与锁补丁代码；全部 3 路后端单测/集成测分片 100% 跑在真实 PostgreSQL 上，开发、CI、Staging、Production 数据库语义完全一致；新增路由不再可能意外跨 `await` 占用同步 DB 连接。
- **成本**：本地运行后端 pytest 需要本机 PostgreSQL 服务（或配置 `DATABASE_URL` / `ZENSTORY_TEST_POSTGRES_ADMIN_URL`）。
