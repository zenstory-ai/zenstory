# Railway staging 整套按测试窗口运行

## Problem

[原有素材栈窗口](2026-10-17-staging-ingestion-test-windows.md)只覆盖 Prefect 两个进程，另外四个服务持续运行。Git 自动部署和手动测试必须具备显式的唤醒入口，且不能在 Wait for CI 中等待被本次检查阻塞的部署。

## Decision

新增[测试窗口工作流与手册](../../../../docs/ops/staging-window.md)，仅管理固定 staging 的六个现有服务。main 工作流负责预启，Railway staging 成功事件核对实际服务，手动窗口支持续期，每小时执行空闲检查。生产 tag、发布来源和 CI/E2E 验收条件保持原样。启用前独立核验 staging Project Token 的权限和完整停启。控制器上线与功能开关分离，代码合入不代表已启用。

## Alternatives considered

- Railway Serverless 可以由访问触发唤醒，但不能在 Worker 持续轮询时保证休眠，也无法替代队列排空与恢复门禁。
- 全账号 SSH 密钥可复用人工运维脚本，但会让 GitHub 具备生产权限。采用隔离 staging 的短生命周期私网探针，代价是额外启动时间和沙箱用量。
- 固定时间停机容易实现，但会打断跨时区开发。窗口、流量、任务和部署状态共同决定是否关闭。

## Consequences

服务关闭期间的人工测试必须先开窗。历史非终态任务、含糊的部署状态和探针失败都可能减少节省。保留卷和备份继续计费，真实节省以启用后的账单为准。控制逻辑不改模型调用、生产进程、业务数据结构或计费规则。
