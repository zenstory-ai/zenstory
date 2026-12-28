# 反馈的项目以当前页面为准

## Problem

反馈弹窗附带的调试上下文取自 `sessionStorage` 里最近一次 AI 运行，切换项目时不更新。作者在甲项目用过 AI、再到乙项目提交反馈，记录里的 `project_id` 就是甲，与 `source_route` 矛盾。

## Decision

- 页面路径是 `/project/:projectId` 时，提交的 `project_id` 取自路径，本标签页还没有 AI 运行时也一样；其他页面（如项目列表）沿用最近一次运行的项目。
- `agent_run_id`、`trace_id`、`agent_session_id` 照常附带，作为「最近一次运行」的线索。它可能属于另一个项目，可用 run ID 查到所属项目。后端按独立字段保存，不要求两者一致。

## Alternatives considered

- **项目不一致时丢弃整份快照。** 最强理由：记录里不会出现跨项目的组合。未采用：刚生成的内容往往正是反馈对象，丢掉就失去唯一线索。
- **快照按项目分别保存。** 最强理由：每个项目都有自己的最近一次运行。未采用：在新项目里没有记录时仍要退回最近一次运行，多一层状态却没有解决同一个问题。

## Consequences

- `project_id` 与 `source_route` 一致，按项目检索反馈可靠。
- 代价：看反馈的人要知道 run 与 project 可能不属于同一个项目。
