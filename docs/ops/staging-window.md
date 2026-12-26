# Railway staging 测试窗口

只控制 `precious-sparkle / staging` 现有六个服务。不会删除 deployment、数据库、卷或上传文件。生产发布仍由原有 tag 和 provider Git 集成负责，生产工作流不调用启停脚本。启动阶段可能需要数分钟，在收到就绪结果前不要开始测试。

## 日常使用

在 GitHub Actions 的 **Staging window** 选择 main 发起 `open`，可选 90、180、360 分钟。重复开启只延长保护时间。手动验收、长时间调试和演示前主动开启并按需续期。关闭后普通浏览器请求无法唤醒整套环境。线上自动化尚未接通时，使用下方本地入口。

- `status` 查询六个服务的平台状态，不能代替 API 和 Worker 验收。
- `open` 按顺序恢复两套 PostgreSQL、Redis、Prefect Server、Worker、API。验证服务身份、Prefect 注册、Worker 心跳和公开 readiness。已在运行的服务不重启。
- `close` 表示主动结束测试窗口，可以提前结束保护期，但仍受 HTTP 活跃和双重排空门禁约束。提示保留在线表示本次未停机。
- 启用后每小时 UTC 第 37 分钟检查空闲，GitHub 可能延迟调度。保护期内、90 分钟内有普通 API 访问、最近部署、部署冲突或存在未结束任务时，不自动停机。健康检查不算用户访问。不要把访问日志当作在途 SSE 连接清单。
- 关闭前保存工作池状态和部署来源，暂停池，跨至少一个心跳周期复查任务与心跳。先停止 API 防止新提交，再检查任务、停止 Worker、验证离线、停止 Prefect Server，最后停止 Redis 和两个数据库。部分失败时尝试恢复。工作池原先手动暂停的，保持暂停。
- 排空只读检查 `ingestion_jobs` 和 Prefect flow runs。过期 pending 也会阻止关闭。通过应用原有素材列表的超时核对流程处理，禁止通过本脚本强改业务状态或清表。

本地应在可信主线代码、有效的 Railway CLI 登录环境里执行。GitHub 操作和本地操作不能并发。自动化启用后优先用同一 GitHub 队列。

```sh
python3 scripts/ci/staging_window.py status
python3 scripts/ci/staging_window.py open --minutes 180
python3 scripts/ci/staging_window.py idle
python3 scripts/ci/staging_window.py close
```

## 接入与回滚

1. 创建 GitHub Environment `staging-window`，限定受信的 main 来源。使用 Railway 项目 Settings → Tokens 创建**仅绑定 staging** 的 Project Token，保存为该 Environment 的 `STAGING_RAILWAY_TOKEN`。不要使用账号令牌、生产令牌、SSH 私钥或仓库级通用凭据。
2. 仓库变量 `STAGING_WINDOWS_ENABLED` 默认关闭。先在 main 手动运行 status 和 open，验证作用域、专用令牌的实际权限、私网沙箱和 Prefect 回执。探针仅在临时 staging 私网沙箱中读取内部连接，自动关闭沙箱，另有 10 分钟空闲销毁兜底。沙箱本身会按使用计费。
3. 在没有开发者测试和并发部署的窗口，用同一 staging 令牌在可信终端完成一次 close → status → open。核对原 deployment、数据卷、实际 readiness、旧 Worker 离线、新心跳、工作池状态和最小读写验收。失败时保持或恢复在线，不启用自动关闭。不要把凭据写入命令历史、日志或仓库。
4. 经演练后把仓库变量设为字符串 `true`。main 上涉及后端、前端或本控制器的 push 会预启依赖。Railway Wait for CI 期间不等待同一提交的 Git 部署完成。Railway staging 的部署成功事件再核验并开窗。检查 GitHub Environment 能否接受来自 Railway 的部署事件。过期事件和重叠部署不当作验收成功。验证实际主线 push、Web Preview、手动 staging 续费提醒 dry run、已关闭环境的再次唤醒与空闲回收。PR CI 和本地 E2E 不需要云凭据。
5. 回滚时先禁用变量，等待队列清空，再在 main 手动 open 并确认服务全部在线。未解决的 partial stop、数据库来源变化或遗留暂停状态必须核对后再恢复。不要把旧镜像重新发布到服务。手动检查可参考[素材栈恢复细则](staging-ingestion-test-windows.md)。

自动启停只使用现有部署的 Stop / Restart。若最近一次构建已跳过或失败，只允许恢复唯一仍为 SUCCESS 且归属于固定服务和环境的部署，并阻止自动关闭，直到有新的成功部署。若来源无法确认，保留现场并报告。部署控制器使用 GitHub [并发队列](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idconcurrency) 的 `queue: max`。旧版 actionlint 可能尚未识别这个字段。
