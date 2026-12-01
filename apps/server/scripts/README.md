# Scripts

## release_preflight_check.py

检查发布配置和 Alembic head。

### 用法

```bash
cd apps/server
python scripts/release_preflight_check.py --strict --probe-upload-storage
```

检查项：
- `ENVIRONMENT`（strict 模式要求 production/staging）
- `JWT_SECRET_KEY` 强度
- `ALLOW_LEGACY_UNTYPED_TOKENS` / `ALLOW_LEGACY_REFRESH_WITHOUT_JTI`
- `CORS_ORIGINS`
- `RATE_LIMIT_BACKEND`
- Zpay 配置
- 上传存储：校验 `UPLOAD_*` 配置；`--probe-upload-storage` 用 API 同一签名路径对 `preflight/` 下随机合成对象做 PUT/GET/DELETE 并比对 SHA-256，只输出固定原因分类。strict 模式下 S3 后端必须带该参数。生产用法见 [release-ci-cd](../../../docs/ops/release-ci-cd.md#upload-storage-acceptance)
- Alembic heads 是否唯一


## update_official_skill_content.py

数据库中已存在的官方 skill 内容维护：默认只验证并回滚，`--apply --backup` 才提交。按当前 ID、名称、来源、状态及旧描述/指令进行 CAS，不创建/重命名技能，不改用户引用或社区内容。详见[写作配置维护](../../../docs/agent-writing-guidance.md)。脚本不内置提示词或官方技能默认内容。


## refresh_disposable_email_domains.py

从上游 [disposable-email-domains](https://github.com/disposable-email-domains/disposable-email-domains)（CC0）刷新 `config/disposable_email_domains.txt`，文件头写入解析出的提交 SHA。

```bash
cd apps/server
python scripts/refresh_disposable_email_domains.py            # 上游 main
python scripts/refresh_disposable_email_domains.py --ref <sha>  # 指定提交
```

条目格式不合法或数量过少时拒绝写入。提交前看 diff，再跑 `tests/test_api/test_registration_email_domain_denylist.py`（含主流邮箱不在名单内的检查）。
