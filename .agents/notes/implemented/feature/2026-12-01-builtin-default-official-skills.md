# Agent Note: 官方技能改为内置默认启用，按用户持久化退订

Status: implemented

关联：[2026-10-11-official-skill-text-hidden-and-identity-rule](2026-10-11-official-skill-text-hidden-and-identity-rule.md)（官方技能正文对用户隐藏、仅 agent 读取）、[2026-11-26-skill-catalog-resources-and-replay](2026-11-26-skill-catalog-resources-and-replay.md)（L1 目录、资源白名单与冷回放）、[2026-11-29-prompt-craft-v2-and-l3-genre-packs](2026-11-29-prompt-craft-v2-and-l3-genre-packs.md)（L3 题材包与「章节审稿」）。

## Problem

2026-11-29 发布后 44.5 小时的生产审计表明，官方技能采用「用户手动逐个从发现页添加进 `user_added_skill`」模式导致严重覆盖缺口：

- 72 名活跃用户中有 45 名（62.5%，占 33.4% 消息）启用技能数为 0，从未收到过 L1 技能目录，也无法触达 L3 题材参考包（`references/题材-*.md`）。
- 101 名新注册用户中只有 14 名（13.9%）添加了官方技能。
- 新上架的官方技能「章节审稿」全站仅有 3 名用户添加（`add_count=3`），因为新上架不会对存量用户生效，老用户也不会反复回发现页手动补点。

## Decision

采用**方案 A：已核准官方技能内置默认启用 + `UserAddedSkill(is_active=False)` 持久化退订**，零数据库迁移、零新增 API 端点、零前端同步按钮噪音：

1. **运行时统一视图**（`apps/server/agent/skills/active_skills.py`）：
   - `load_active_skills(session, user_id)` 将所有 `PublicSkill(source="official", status="approved")` 视为默认对全部用户启用（涵盖新用户、老用户以及未来新发布的官方技能），仅当该用户存在 `UserAddedSkill(user_id, public_skill_id, is_active=False)` 退订行时跳过。
   - 保持确定的三段排序以稳定系统提示词 KV 前缀缓存：
     1. 启用的自建技能 `UserSkill`，按 `(created_at, id)`；
     2. 启用的已添加非官方公共技能（`source != "official"`），按 `(UserAddedSkill.added_at, UserAddedSkill.id)`；
     3. 启用的已核准官方技能（`source == "official"`），按 `(PublicSkill.created_at, PublicSkill.id)`；若存在既有 `UserAddedSkill` 行则保留其 `custom_name` 与 `added_id`，否则为虚拟内置项（`added_id=None`、`id=public.id`）。
   - `find_active_skill`、`resolve_selected_skills`、`load_skill`、`read_skill_resource` 与冷回放 `rehydrate_skill_tool_result` 均基于规范 `skill.id`（`public.id`）与可选 `added_id` 运作，无需 `UserAddedSkill` 行即可完整工作；一旦用户退订（`is_active=False`），冷回放与工具调用均立刻失效。
2. **技能接口与退订持久化**（`apps/server/api/skills.py`、`apps/server/api/public_skills.py`、`apps/server/services/skill_package_service.py`）：
   - `services/skill_package_service.py` 新增 `list_active_official_skills` 与 `set_official_skill_active`（savepoint 内处理并发 `IntegrityError`，绝不改动 `PublicSkill.add_count`），并在 `resolve_owned_skill` 支持用虚拟官方技能的 `PublicSkill.id` 解析（依然经 `_require_visible_content` 返回 403，官方正文与资源保持 100% 隐藏）。
   - `GET /api/v1/skills` 与 `GET /api/v1/skills/my-skills` 默认返回全部未退订的已核准官方技能（有既有链接时返回 `added.id` 与 `custom_name`，无链接时返回 `public.id`；英文界面走 `localized_skill_text` 并支持英文搜索）。
   - `GET /api/v1/public-skills` 与 `GET /api/v1/public-skills/{id}` 的 `is_added` 对官方技能反映当前是否启用（无退订行或 `is_active=True` 为 `True`，`is_active=False` 为 `False`）。
   - **退订持久化**：对官方技能执行 `DELETE /api/v1/public-skills/{id}/remove`、`DELETE /api/v1/skills/{id}`、`PUT /api/v1/skills/{id} {"is_active": false}` 或 `POST /api/v1/skills/batch-update`（`disable`/`delete`，同时兼容 `UserAddedSkill.id` 与虚拟 `PublicSkill.id`）一律 upsert `UserAddedSkill(is_active=False)`，**绝不硬删除行**（否则会立刻重新变为默认启用），也不增减 `PublicSkill.add_count`。
   - **重新启用**：对已退订的官方技能执行 `POST /api/v1/public-skills/{id}/add`、`PUT /api/v1/skills/{id} {"is_active": true}` 或 `batch-update(action="enable")` 将 `is_active` 翻回 `True`（不刷高 `add_count`）；对已默认启用的官方技能调 `POST /add` 返回 `success=False, message="Skill already added"`，不插冗余行也不刷高 `add_count`。
   - 社区技能（`source="community"`）保持原有 opt-in 语义：手动添加插行并递增 `add_count`，移除/批量删除硬删除行并原子递减 `add_count`。
3. **前端零改动**：现有 `SkillsPane`、`MySkillsTab`、`DiscoverSkillsTab` 与 `SlashSkillMenu` 直接消费 `GET /skills`、`GET /skills/my-skills`、`GET /public-skills` 及 `remove` / `add` / `batch-update`，天然支持内置官方技能的选择、移除（退订）与重新添加，无需引入同步按钮或横幅。

## Alternatives considered

- **新用户注册自动批量插入 `user_added_skill` 行 + 新增 `POST /public-skills/sync-official` 与前端一键同步 UI**：
  - 最强理由：保留了「必须有 `user_added_skill` 行才启用」的原有数据模型，不改动 `load_active_skills` 与测试夹具对官方技能的默认可见性假设。
  - 没采用：每次注册都要写入 15+ 行 `user_added_skill` 并对同一批 `public_skill` 行争抢 `add_count` 锁；新官方技能上架后存量用户仍无法自动获益，还需要在侧栏和技能页增加多处「一键同步」UI，对创作者过于繁琐嘈杂；并且需要额外维护一次性存量回填脚本。
- **在 `DELETE /public-skills/{id}/remove` 对所有公共技能（含社区技能）统一改成软停用**：
  - 最强理由：官方与社区技能共用同一套 `remove` 逻辑，分支更少。
  - 没采用：社区技能的 `add_count` 与并发计数契约（`test_public_skill_counts_postgres.py`、`test_billing_public_skills_contract_e2e.py`）要求移除社区技能时硬删除行并递减 `add_count`；仅对内置默认启用的官方技能使用 `is_active=False` 退订，既守住了社区计数契约，又解决了官方技能退订持久化问题。

## Consequences

- **收益**：全部新老用户立即可用所有已核准官方技能（含「章节审稿」与 L3 题材包），未来新上架官方技能发布即全量生效；零表结构迁移、零新增接口、零注册写放大、零前端同步噪音；用户依然可以通过既有 UI 移除/关闭任何不需要的官方技能且持久生效，也可随时在发现页重新启用；KV 前缀缓存排序保持完全确定。
- **代价与后续**：
  - 官方技能的 `PublicSkill.add_count` 仅反映历史累计添加数，不再随默认暴露或退订/重开波动（社区技能的 `add_count` 计数语义不变）。
  - 所有把 `PublicSkill` 省略 `source` 参数（模型默认 `source="official"`）当作社区技能测试的旧测试夹具，需显式标注 `source="community"` 或更新为退订断言（本批已同步更新）。
  - L2 技能正文引导模型首次读取 `references/题材-*.md` 仍需另行通过 `scripts/update_official_skill_content.py` 做 CAS 补丁（本批不改动生产库）。
