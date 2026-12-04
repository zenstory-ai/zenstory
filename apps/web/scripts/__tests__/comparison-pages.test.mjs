import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { finalizeSite } from '../build-site-layout.mjs'
import {
  LANGS, assertPinnedGitHubSource, createOrgSandbox, escapeHtml, graphOf,
  loadContent, matches, otherLang, outPath, readOutput, richIn, richText,
  routeIn, runScript, urlIn, webRoot,
} from './helpers.mjs'

const projects = loadContent('projects')
const comparisons = loadContent('comparisons')
const AXES = ['fit', 'environment', 'configuration', 'files', 'version', 'review']
const EXPECTED_PROJECTS = ['oh-story', 'dsh', 'workbench']
const EXPECTED_SOURCE_SHAS = {
  'oh-story': '070d744b075024b530d1befbaa2474531f4700a1',
  dsh: '493cd7793f69d4c02e19a4431d161b5284e7ad38',
  workbench: '9bad4fd5f5f14f2ac77372caf177c598aa238a9d',
}
const EXPECTED_DSH_UPSTREAM_COMMIT = 'abe96630d115afbd528f2329e2d8d604d5d5673c'
const EXPECTED_DSH_MANIFEST_SOURCE = 'https://github.com/zenstory-ai/oh-story-dsh/blob/493cd7793f69d4c02e19a4431d161b5284e7ad38/packages/knowledge/oh-story/manifest.json#L1-L12'

test('writing workflow comparison renders three source-backed choices across the same six axes in each language', (t) => {
  assert.equal(comparisons.length, 1)
  const comparison = comparisons[0]
  assert.equal(comparison.slug, 'writing-workflows')
  assert.match(comparison.checked_on, /^\d{4}-\d{2}-\d{2}$/)
  assert.deepEqual(comparison.options.map((o) => o.project), EXPECTED_PROJECTS)
  assert.match(comparison.disclosure.en, /first-party/i)
  assert.match(comparison.disclosure.zh, /第一方|自有项目选择指南/)
  assert.match([comparison.disclosure.en, ...comparison.boundaries.en].join(' '), /not (?:an )?independent|not a benchmark/i)
  assert.match([comparison.disclosure.zh, ...comparison.boundaries.zh].join(' '), /不是.*独立|不是.*基准|不构成.*独立/)
  assert.match(comparison.answer.en, /both DSH Web and ZenStory.*browser.*host, files and account boundary/i)
  assert.match(comparison.answer.zh, /DSH Web 和 ZenStory.*浏览器.*宿主、文件与账户/)

  const outDir = mkdtempSync(join(tmpdir(), 'zenstory-comparison-'))
  t.after(() => rmSync(outDir, { recursive: true, force: true }))
  runScript('build-org-pages.mjs', outDir)

  const route = `/compare/${comparison.slug}`
  for (const option of comparison.options) {
    const project = projects.find((c) => c.slug === option.project)
    assert.ok(project)
    const sourceGroups = LANGS.map((lang) => {
      const sources = option.sources[lang]
      assert.ok(sources.length > 0)
      const urls = sources.flatMap((s) => matches(s, /\]\((https:\/\/[^)]+)\)/g).map((m) => m[1]))
      assert.equal(urls.length, sources.length)
      for (const source of urls) assertPinnedGitHubSource(source, project.github, EXPECTED_SOURCE_SHAS[option.project])
      return urls.sort()
    })
    assert.deepEqual(sourceGroups[0], sourceGroups[1])
  }

  const [direct, dsh, workbench] = EXPECTED_PROJECTS.map((slug) => comparison.options.find((o) => o.project === slug))
  assert.match(dsh.version.en, /pinned|bundled/i)
  assert.match(dsh.version.zh, /固定|内置|随附|捆绑/)
  assert.match(dsh.version.en, /0\.7\.10/)
  assert.ok(dsh.version.en.includes(EXPECTED_DSH_UPSTREAM_COMMIT.slice(0, 7)) && !dsh.version.en.includes(EXPECTED_DSH_UPSTREAM_COMMIT))
  assert.ok(dsh.sources.en.includes(`[Pinned upstream release and commit](${EXPECTED_DSH_MANIFEST_SOURCE})`))
  assert.ok(dsh.sources.zh.some((s) => s.endsWith(`](${EXPECTED_DSH_MANIFEST_SOURCE})`)))
  assert.match(direct.version.en, /070d744/)
  assert.match(`${direct.version.en} ${dsh.version.en}`, /not (?:assume|your standalone)|separately bundled DSH snapshot/i)
  assert.match(`${direct.version.zh} ${dsh.version.zh}`, /不要默认.*DSH.*快照|不是你另装的 Oh Story/)
  assert.ok(dsh.version.en !== direct.version.en && dsh.version.en !== workbench.version.en)
  assert.match(`${comparison.disclosure.en} ${workbench.fit.en} ${workbench.environment.en}`, /ZenStory Workbench.*account-based.*Self-hosting is separate/i)
  assert.match(`${comparison.disclosure.zh} ${workbench.fit.zh} ${workbench.environment.zh}`, /ZenStory 工作台.*(?:自托管|自己部署)是另一回事/)
  for (const field of ['checklist', 'boundaries']) assert.equal(comparison[field].en.length, comparison[field].zh.length)

  for (const lang of LANGS) {
    const url = urlIn(lang, route)
    const html = readOutput(outDir, outPath(lang, route))
    const article = matches(html, /<article class="comparison">([\s\S]*?)<\/article>/g)[0][1]
    assert.equal(matches(html, /<h1\b/g).length, 1)
    assert.ok(article.includes(`<h1>${escapeHtml(comparison.title[lang])}</h1>`) && !article.includes(escapeHtml(comparison.title[otherLang(lang)])))
    assert.ok(article.includes(richIn(lang, comparison.answer[lang])) && !article.includes(richText(comparison.answer[otherLang(lang)])))
    assert.ok(article.includes(richIn(lang, comparison.disclosure[lang])))
    for (const option of comparison.options) {
      for (const axis of AXES) {
        assert.ok(option[axis][lang].trim() && article.includes(richIn(lang, option[axis][lang])) && !article.includes(richText(option[axis][otherLang(lang)])))
      }
      for (const source of option.sources[lang]) assert.ok(article.includes(richIn(lang, source)))
    }
    for (const field of ['checklist', 'boundaries']) {
      for (const item of comparison[field][lang]) assert.ok(article.includes(`<li>${richIn(lang, item)}</li>`))
    }
    for (const axis of AXES) {
      const sec = matches(article, new RegExp(`<section aria-labelledby="axis-${axis}">([\\s\\S]*?)<\\/section>`, 'g'))[0][1]
      assert.equal(matches(sec, /<li>/g).length, 3)
      for (const project of EXPECTED_PROJECTS) assert.equal(matches(sec, new RegExp(`href="${routeIn(lang, `/${project}`)}"`, 'g')).length, 1)
    }
    assert.equal(matches(html, /<link\b[^>]*rel="canonical"[^>]*>/gi).length, 1)
    assert.ok(html.includes(`<link rel="canonical" href="${url}">`) && html.includes(`<link rel="alternate" hreflang="${lang === 'zh' ? 'zh-CN' : 'en'}" href="${url}">`))
    assert.equal(matches(html, /<meta\b[^>]*property="og:url"[^>]*>/gi).length, 1)
    assert.ok(html.includes(`<meta property="og:url" content="${url}">`) && html.includes('<meta property="og:type" content="article">'))
    const graph = graphOf(html)
    assert.deepEqual(graph.map((n) => n['@type']), ['Organization', 'TechArticle', 'BreadcrumbList'])
    assert.deepEqual([graph[1].url, graph[1]['@id'], graph[1].dateModified, graph[1].headline, graph[1].inLanguage, graph[1].publisher['@id']], [url, `${url}#article`, comparison.checked_on, comparison.title[lang], lang === 'zh' ? 'zh-CN' : 'en', 'https://zenstory.ai/#org'])
    assert.deepEqual(graph[2].itemListElement.map((i) => i.item), [urlIn(lang, '/'), url])

    for (const entry of ['/', '/projects', ...EXPECTED_PROJECTS.map((s) => `/${s}`)]) {
      assert.ok(readOutput(outDir, outPath(lang, entry)).includes(`href="${routeIn(lang, route)}"`))
    }
    for (const project of projects.filter((c) => !EXPECTED_PROJECTS.includes(c.slug))) {
      assert.ok(!readOutput(outDir, outPath(lang, `/${project.slug}`)).includes(`href="${routeIn(lang, route)}"`))
    }
  }

  runScript('build-docs-pages.mjs', outDir)
  writeFileSync(join(outDir, 'index.html'), readFileSync(join(webRoot, 'index.html'), 'utf8'))
  finalizeSite(outDir)
  const siteMap = readFileSync(join(outDir, '_site/sitemap.xml'), 'utf8')
  const appMap = readFileSync(join(outDir, '_app/sitemap.xml'), 'utf8')
  for (const lang of LANGS) assert.equal(siteMap.split(`<loc>${urlIn(lang, route)}</loc><lastmod>${comparison.checked_on}</lastmod>`).length - 1, 1)
  assert.ok(!appMap.includes('/compare/'))

  const articles = loadContent('articles')
  const topicURLs = LANGS.reduce((sum, lang) => sum + loadContent('guide-topics').reduce((total, topic) => total + Math.max(1, Math.ceil([...loadContent('guides'), ...articles.filter((a) => a.langs.includes(lang))].filter((i) => i.topic === topic.slug).length / 24)), 0), 0)
  const bilingual = 4 + projects.length + loadContent('guides').length + articles.filter((a) => a.langs.includes('en')).length + comparisons.length + loadContent('glossary').length
  assert.equal(matches(siteMap, /<loc>/g).length, bilingual * 2 + topicURLs + articles.filter((a) => !a.langs.includes('en')).length + 24 + 2)
  assert.equal(matches(appMap, /<loc>/g).length, 2)
})

test('comparison identities reject traversal, unknown or duplicate options and duplicate routes before writing', (t) => {
  const root = createOrgSandbox(t, 'zenstory-invalid-comparisons-')
  const valid = comparisons[0]
  const replaceOption = (options, index, project) => options.map((o, i) => (i === index ? { ...o, project } : o))
  for (const invalid of [
    [{ ...valid, slug: '../escape' }], [{ ...valid, slug: undefined }], [{ ...valid, slug: 123 }],
    [{ ...valid, options: replaceOption(valid.options, 0, 'unknown') }],
    [{ ...valid, options: replaceOption(valid.options, 1, valid.options[0].project) }],
    [valid, valid],
  ]) {
    writeFileSync(join(root, 'content/comparisons.json'), JSON.stringify(invalid))
    const out = join(root, 'output')
    const result = runScript('build-org-pages.mjs', out, root, { allowFail: true })
    assert.notEqual(result.status, 0)
    assert.match(result.stderr, /Invalid comparison identity|Invalid comparison options|Duplicate comparison route/)
    assert.equal(existsSync(out), false)
  }
})
