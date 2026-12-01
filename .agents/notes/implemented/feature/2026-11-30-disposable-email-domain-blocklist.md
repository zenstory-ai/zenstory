# Agent Note: 注册时屏蔽公开的临时邮箱域名

Status: implemented

Builds on [按服务端配置屏蔽特定邮箱域名注册](2026-11-06-registration-email-domain-denylist.md).

## Problem

临时邮箱（一次性收件地址）可以零成本批量注册新账号，绕过按账号计算的免费额度。已有的 `REGISTRATION_BLOCKED_EMAIL_DOMAINS` 只能逐个手工加域名，临时邮箱服务有上万个域名且不断新增，手工维护跟不上。

## Decision

- 名单来源：开源项目 [disposable-email-domains](https://github.com/disposable-email-domains/disposable-email-domains)（CC0，PyPI 等也在用）。整份名单原样放进仓库 `apps/server/config/disposable_email_domains.txt`，文件头记录上游提交 SHA 和许可。首个版本来自 `41ba7828`，10,487 个域名。
- 刷新：`apps/server/scripts/refresh_disposable_email_domains.py [--ref <ref>]` 把 ref 解析成提交 SHA，下载该提交的名单，格式校验和数量下限不过就拒绝写入。刷新是普通代码改动，走 PR、CI 和发布；运行时不联网。
- 匹配：复用已有检查。`is_registration_email_blocked` 先看运营配置名单，再看公开名单，都按 ASCII 域名逐级比较本身和父域名（与上游 README 的用法一致），所以覆盖的入口、答复、错误码、不泄露账号状态、已有账号不受影响等规则全部沿用旧决定，不新增入口代码。
- 误报豁免：`REGISTRATION_ALLOWED_EMAIL_DOMAINS`（逗号分隔，写法同屏蔽名单）只把域名从公开名单中豁免，不能豁免运营配置的屏蔽。改环境变量随部署生效，不必等名单刷新发版。
- 日志：`registration_email_domain_blocked` 增加 `reason`（`configured` / `disposable`），仍不记地址。
- 名单文件缺失时抛错（注册返回 500），不会静默放行；测试检查文件存在、带提交 SHA、格式正确，且不含主流邮箱（qq、163、126、gmail、outlook 等）。

## Alternatives considered

- **依赖 PyPI 包 `disposable-email-domains`**。最强理由：一行依赖，升级用包管理器。否决：新增依赖需要单独授权；升级仍要改锁文件发版，并不比刷新一个文件省事；包内容不在仓库 diff 里，名单变化难以审阅。
- **运行时从 GitHub 拉取并定期刷新**。最强理由：名单永远最新，不用发版。否决：注册路径依赖外部网络，GitHub 不可达时要么放行（失效）要么拒绝（误伤）；上游一次错误提交会立即影响生产，没有审阅机会。
- **把公开名单塞进 `REGISTRATION_BLOCKED_EMAIL_DOMAINS`**。最强理由：零代码。否决：上万个域名的环境变量难以审阅和维护，也混淆了运营私有名单与公开名单（前者按旧决定不进仓库）。
- **不提供豁免变量，误报靠刷新名单修**。最强理由：少一个配置项。否决：上游误报需要先给上游提 PR 或本地改文件再发版，期间真实用户无法注册；豁免变量成本很低。

## Consequences

- 收益：主流临时邮箱默认无法注册，无需各环境逐一配置；名单变化可审阅、可回滚。
- 代价：仓库多一个约 150KB 的数据文件；名单不会自动更新，需要定期运行刷新脚本；新出现的临时邮箱域名在刷新前仍可注册，只是提高成本。
- 已在这些域名上的账号与旧决定一致：已验证账号照常登录、找回密码和使用；未完成验证的注册不能再发码或完成验证；已有账号不能把邮箱改成名单内地址。

## Verification

`apps/server/tests/test_api/test_registration_email_domain_denylist.py`：未配置任何环境变量时临时域名及其子域名被拒、相似域名不误伤、豁免只作用于公开名单、`/register` 拒绝临时邮箱且不建号不发信，以及名单文件来源、格式和主流邮箱检查。
