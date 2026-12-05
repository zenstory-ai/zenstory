# 外语用户适配修复与 10 语种界面支持

## Problem

排查生产库近 7 天与近 30 天非简体中文活跃用户后，发现两类核心体验问题：

1. **外语创作与界面中文泄漏**：
   - 加载中文官方 Skill 提示词时未向模型注入语言隔离边界，导致印尼语、英文/乌尔都语用户在写外语故事时被创建中文文件名（如 `第一集 倒计时七天`、`分集大纲`），日语用户写韩国题材时发生第三语种漂移（韩文文件 `전체 구성 (1판)`）。
   - 章节编号识别（`title_sequence.py`、`novel_text.py`、`novelChapterSplit.ts`）缺少孟加拉语、阿拉伯语、韩语、日语、印尼语等章节词与非拉丁数字，导致真实孟加拉语用户出现双重前缀（`Chapter 1: পর্ব ১: ...`），西语等用户被硬加英文 `Chapter N:`。
   - 外语用户可见多处中文泄漏：`load_skill`/`read_skill_resource` 卡片直接显示中文技能名、持久化思考截断提示写死 `…（思考过程过长，已截断保存）`、项目阶段推断写死 `已写至第N集`、TXT 导出文件名写死 `_正文.txt`、`en/errors.json` 与 `en/materials.json` 混入字面量 `"第一章"`。
   - 前后端 20+ 处判断写成 `lang == "en"` / `lang.startsWith("en")` 而非 `isZhLocale`，在扩展新语言后会将所有非 `en` 外语回退为简体中文。
2. **仅提供简中/英文两套 UI，未覆盖近 30 天真实外语主力语种**：
   - 近 30 天活跃外语用户涵盖繁中、印尼语、葡语、西语、俄语、日语、韩语、越南语等主流市场。
   - 既有构建插件 `locale-bundle-plugin.ts` 用 `indexOf('-')` 解析虚拟包名，且多处 `.split('-')[0]` 会破坏 `zh-TW`。

## Decision

1. **将工作台 UI 语言扩展至 10 种主流 LTR 语言**：
   - 支持集合统一为 `zh`、`zh-TW`、`en`、`id`、`pt`、`es`、`ru`、`ja`、`ko`、`vi`，前后端单一真值分别为 `apps/server/models/user_preference.py` + `apps/server/core/i18n.py` 与 `apps/web/src/lib/localeNamespaces.ts`。
   - 保留 `zh-TW`/`zh-HK`/`zh-MO`/`zh-Hant` -> `zh-TW` 的规范化映射；将 `locale-bundle-plugin.ts` 解析改为 `lastIndexOf('-')`；保持每个语种独立按需分包，避免首屏加载多语包。
   - 将 `LanguageSwitcher`、`Dashboard` 快捷语言选择、`SettingsDialog` 统一升级为原生语言名称（endonyms）的 10 语选择器；`check-i18n-keys.ts` 支持 i18next 复数后缀归一与 `{{placeholder}}` 强校验并覆盖全部 10 语。
2. **全链路消除外语中文泄漏与非拉丁语写作缺陷**：
   - 模型层：在 `agent/service.py` 强化防中文模板文件名与防第三语种漂移规则；在 `agent/tools/mcp_tools.py` 加载中文 Skill/资源时向非中文用户返回英文 `language_fence` 并透传本地化 `display_name`（同时通过 `stream_adapter.py` 与 `ReadAndMetaToolCards.tsx` 屏蔽原始中文技能名）。
   - 章节与切分：`title_sequence.py`、`novel_text.py`、`novelChapterSplit.ts` 统一支持 10 语及孟加拉语、阿拉伯语、法语、德语、意大利语、乌尔都语的章节标题与数字；`_chapter_title` 已有编号前缀时不重复加前缀，缺前缀时按语言与文本脚本补原生章节词。
   - 前后端反转判断清理：统一改为 `isZhLocale` / `is_zh_language` + `getBcp47Locale`；官方技能目录补齐繁中（`OFFICIAL_SKILL_ZH_TW`）并对所有非中文返回英文；思考过程持久化与展示层均按当前语言本地化截断提示；文件夹类型识别优先匹配确定性文件夹 ID 后缀。
3. **顺带修复 `app.zenstory.ai` 两项 GEO 路由回归**：
   - 将 `indexnow-key` 纳入 `apiFallbackExcludedPaths` 并将 `1e4acbc11fe3407a8a641d69a13af696.txt` 从 SPA catch-all 排除并附加 `Cache-Control: private, no-store`，确保 app 域名不暴露 IndexNow key。
   - 为 `sitePaths/index.html` 增加单跳 308 跳转到 `zenstory.ai/:path`。

## Alternatives considered

1. **同步上线全部 13 种语言（含阿拉伯语 `ar`、孟加拉语 `bn`、法语 `fr`）**：
   - 最强理由：可直接 100% 覆盖近 30 天出现过的每一种外语（包括 1-2 位阿语/孟加拉语用户）。
   - 拒绝原因：近 30 天 `bn` 与 `fr` 仅 1 位活跃用户、`ar` 仅 2 位，且阿拉伯语 RTL 涉及编辑器、聊天流、弹窗与侧边栏的全局双向排版镜像，仓促上线易引入局部排版错位。优先提供 10 种主流 LTR 语言，同时在后端写作/章节解析层保留对阿语、孟加拉语、法语的完整兼容，这些用户在英文界面下也能顺畅用母语创作。
2. **仅维护 `zh` / `en` 两套 UI，借助浏览器自动翻译服务其他语种**：
   - 最强理由：零翻译包维护成本，构建产物更少。
   - 拒绝原因：浏览器整页翻译会破坏编辑器正文、代码/模板占位符与写作术语一致性，且无法覆盖印尼语、葡语、西语、日韩越俄等核心海外创作者的首屏转化体验。

## Consequences

- **收益**：10 种主流语言创作者开箱即得母语界面、原生日期/排序格式与零中文泄漏的 AI 写作体验；后端章节识别与语言隔离规则同时惠及所有语种（含未单独做 UI 包的小语种）。
- **成本**：后续新增或修改 `en/*.json` 译文键时，需同步维护全部 10 套 locale 文件（由 `lint:i18n` 与 `lint:i18n-keys` 强制门禁兜底）；`apps/web` 构建产物增加 8 套按需加载的虚拟语言分包（不影响单用户首屏下载体积）。
