import assert from 'node:assert/strict'
import { cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test, { after, before } from 'node:test'
import { finalizeSite } from '../build-site-layout.mjs'
import {
  LANGS, LOCALE, OG_LOCALE, assertPinnedGitHubSource, createOrgSandbox, escapeHtml, graphOf,
  loadContent, matches, otherLang, outPath, readOutput, richIn, richText, routeIn, runScript,
  scriptsDir, urlIn, webRoot,
} from './helpers.mjs'

const projects = loadContent('projects')
const glossary = loadContent('glossary')
const org = loadContent('org')

let sharedOrgOut
let sharedDocsOut

before(() => {
  sharedOrgOut = mkdtempSync(join(tmpdir(), 'zenstory-org-shared-'))
  sharedDocsOut = mkdtempSync(join(tmpdir(), 'zenstory-docs-shared-'))
  runScript('build-org-pages.mjs', sharedOrgOut)
  runScript('build-docs-pages.mjs', sharedDocsOut)
})

after(() => {
  rmSync(sharedOrgOut, { recursive: true, force: true })
  rmSync(sharedDocsOut, { recursive: true, force: true })
})

/** Head invariants of one generated page: canonical, hreflang pair, Open Graph locale, language attributes. */
function assertHead(html, lang, route) {
  const url = urlIn(lang, route)
  assert.match(html, new RegExp(`^<!doctype html>\\n<html lang="${LOCALE[lang]}" data-lang="${lang}">`))
  assert.equal(matches(html, /<link\b[^>]*rel="canonical"[^>]*>/gi).length, 1)
  assert.ok(html.includes(`<link rel="canonical" href="${url}">`))
  for (const [hreflang, target] of [['en', 'en'], ['zh-CN', 'zh'], ['zh', 'zh'], ['x-default', 'en']]) {
    assert.ok(html.includes(`<link rel="alternate" hreflang="${hreflang}" href="${urlIn(target, route)}">`))
  }
  assert.equal(matches(html, /<meta\b[^>]*property="og:url"[^>]*>/gi).length, 1)
  assert.ok(html.includes(`<meta property="og:url" content="${url}">`))
  assert.ok(html.includes(`<meta property="og:locale" content="${OG_LOCALE[lang]}">`))
  assert.ok(html.includes(`<meta property="og:locale:alternate" content="${OG_LOCALE[otherLang(lang)]}">`))
  assert.doesNotMatch(html, /<script\b[^>]*type="module"/i)
  assert.doesNotMatch(html, /localStorage/)
  if (lang === 'en' && route === '/') assert.match(html, /<script data-home-language>/)
  else assert.doesNotMatch(html, /navigator\.language|data-home-language/)
  assert.ok(html.includes(`<a href="${route === '/' ? '/?lang=en' : routeIn('en', route)}" lang="en" hreflang="en"${lang === 'en' ? ' aria-current="true"' : ''}>EN</a>`))
  assert.ok(html.includes(`<a href="${routeIn('zh', route)}" lang="zh-CN" hreflang="zh-CN"${lang === 'zh' ? ' aria-current="true"' : ''}>中文</a>`))
  if (lang === 'zh') {
    const withoutSwitch = html.replace(/<div class="lang-switch"[\s\S]*?<\/div>/, '')
    const bodyOnly = withoutSwitch.slice(withoutSwitch.indexOf('<body>'))
    for (const [, href] of [...matches(withoutSwitch, /href="(\/[^"]*)"/g), ...matches(bodyOnly, /href="https:\/\/zenstory\.ai(\/[^"]*)"/g)]) {
      assert.ok(/^\/(?:zh(?:\/|$)|docs(?:\/|$)|privacy-policy|terms-of-service|llms\.txt|brand\/|org\/|favicon\.svg)/.test(href), `${route} (zh) links off the Chinese site: ${href}`)
    }
    assert.equal(matches(bodyOnly, / lang="zh-CN"/g).length, 0, `${route} (zh) marks fragments zh-CN inside a zh-CN document`)
  }
}

test('task guides render one language per URL with hreflang pairs, primary sources and canonical sitemap entries', (t) => {
  const guides = loadContent('guides')
  const outDir = mkdtempSync(join(tmpdir(), 'zenstory-guides-'))
  t.after(() => rmSync(outDir, { recursive: true, force: true }))
  cpSync(sharedOrgOut, outDir, { recursive: true })
  const routes = guides.map((g) => `/${g.owner}/${g.slug}`)
  assert.equal(new Set(routes).size, routes.length, 'unique guide routes')
  assert.ok(routes.length >= 15)
  const directory = readFileSync(join(webRoot, 'public/llms.txt'), 'utf8')
  const officialSources = new Set([
    'https://agentskills.io/home', 'https://code.claude.com/docs/en/skills',
    'https://code.claude.com/docs/en/plugins', 'https://modelcontextprotocol.io/docs/getting-started/intro',
  ])

  for (const [index, guide] of guides.entries()) {
    const route = routes[index]
    const owner = projects.find((p) => p.slug === guide.owner)
    assert.ok(owner)
    for (const field of ['prerequisites', 'steps', 'outputs', 'verification', 'sources']) {
      assert.equal(guide[field].en.length, guide[field].zh.length, `${route}: mismatched ${field} translations`)
    }
    const sourceGroups = LANGS.map((lang) => matches(guide.sources[lang].join(' '), /\]\((https:\/\/[^)]+)\)/g).map((m) => m[1]).sort())
    assert.deepEqual(sourceGroups[0], sourceGroups[1])
    assert.ok(sourceGroups[0].filter((s) => s.startsWith('https://github.com/')).length >= 4)
    for (const source of sourceGroups[0]) {
      if (guide.slug === 'agent-skills-for-writers' && officialSources.has(source)) continue
      assertPinnedGitHubSource(source, owner.github)
    }
    assert.ok(directory.includes(`](https://zenstory.ai${route})`))

    for (const lang of LANGS) {
      const url = urlIn(lang, route)
      const html = readOutput(outDir, outPath(lang, route))
      assertHead(html, lang, route)
      const article = matches(html, /<article class="guide">([\s\S]*?)<\/article>/g)[0][1]
      assert.equal(matches(html, /<h1\b/g).length, 1)
      assert.ok(article.includes(`<h1>${escapeHtml(guide.title[lang])}</h1>`))
      assert.ok(!article.includes(escapeHtml(guide.title[otherLang(lang)])))
      const contents = matches(article, /<nav class="guide-contents" aria-label="[^"]+">([\s\S]*?)<\/nav>/g)
      assert.equal(contents.length, 1)
      const targets = matches(contents[0][1], /href="#([^"]+)"/g).map((m) => m[1])
      assert.deepEqual(targets, ['before-you-start', 'steps', `example-${lang}`, ...(guide.faq?.length ? ['faq'] : []), 'expected-files', 'verify-result', 'sources'])
      for (const item of guide.faq ?? []) assert.ok(article.includes(`<h3>${escapeHtml(item.q[lang])}</h3><p>`))
      const ids = matches(article, /\sid="([^"]+)"/g).map((m) => m[1])
      assert.equal(ids.length, new Set(ids).size)
      for (const target of targets) {
        assert.ok(ids.includes(target))
        assert.match(article, new RegExp(`<h[23] id="${target}">`))
      }
      assert.ok(article.includes(`<p>${richIn(lang, guide.answer[lang])}</p>`))
      assert.ok(!article.includes(richText(guide.answer[otherLang(lang)])))
      for (const field of ['prerequisites', 'outputs', 'verification', 'sources']) {
        assert.ok(guide[field][lang].length > 1)
        for (const item of guide[field][lang]) assert.ok(article.includes(`<li>${richIn(lang, item)}</li>`))
        for (const item of guide[field][otherLang(lang)]) assert.ok(!article.includes(`<li>${richText(item)}</li>`))
      }
      for (const [heading, text] of guide.steps[lang]) assert.ok(article.includes(`<li><b>${richIn(lang, heading)}</b> ${richIn(lang, text)}</li>`))
      const example = matches(article, /<section class="guide-example" aria-labelledby="example-(\w+)">([\s\S]*?)<\/section>/g)
      assert.equal(example.length, 1)
      assert.equal(example[0][1], lang)
      assert.deepEqual(matches(example[0][2], /<p>([\s\S]*?)<\/p>/g).map((m) => m[1]), guide.example[lang].split(/\n{2,}/).map(escapeHtml))
      assert.doesNotMatch(example[0][2], /<(?:pre|code)\b/)
      assert.ok(article.includes(guide.checked_on))
      assert.ok(article.includes(`href="${routeIn(lang, `/${owner.slug}`)}"`))
      assert.ok(article.includes(`href="${owner.github}"`))
      assert.ok(html.includes('<meta property="og:type" content="article">'))
      const graph = graphOf(html)
      assert.deepEqual(graph.map((n) => n['@type']), ['Organization', 'TechArticle', 'BreadcrumbList'])
      assert.deepEqual([graph[1].url, graph[1]['@id'], graph[1].dateModified, graph[1].headline, graph[1].description, graph[1].inLanguage, graph[1].publisher['@id']], [url, `${url}#article`, guide.checked_on, guide.title[lang], guide.answer[lang], LOCALE[lang], 'https://zenstory.ai/#org'])
      assert.deepEqual(graph[2].itemListElement.map((i) => i.item), [urlIn(lang, '/'), urlIn(lang, `/${owner.slug}`), url])
      const projectArticle = matches(readOutput(outDir, outPath(lang, `/${owner.slug}`)), /<article class="project">([\s\S]*?)<\/article>/g)[0][1]
      assert.ok([`href="${routeIn(lang, route)}"`, `href="https://zenstory.ai${routeIn(lang, route)}"`].some((href) => projectArticle.includes(href)))
      assert.ok(readOutput(outDir, outPath(lang, `/guides/${guide.topic}`)).includes(`href="${routeIn(lang, route)}"`))
    }
  }
  assert.match(readOutput(outDir, 'oh-story/novel-opening'), /<article class="guide article">/)
  assert.match(readOutput(outDir, 'zh/oh-story/novel-opening'), /<h1>黄金三章怎么写/)
  assert.ok(readOutput(outDir, 'glossary/huangjinsanzhang').includes('href="https://zenstory.ai/oh-story/novel-opening"'))
  assert.match(readOutput(outDir, 'novel-to-game/quick-start'), /PRODUCT_BRIEF\.md[\s\S]*qa\/verification\.json|qa\/verification\.json[\s\S]*PRODUCT_BRIEF\.md/)
  assert.match(readOutput(outDir, 'video-recap/capcut-draft'), /export_jianying\.py[\s\S]*--out-dir[\s\S]*draft_content\.json/)

  writeFileSync(join(outDir, 'index.html'), readFileSync(join(webRoot, 'index.html'), 'utf8'))
  finalizeSite(outDir)
  const siteMap = readFileSync(join(outDir, '_site/sitemap.xml'), 'utf8')
  const appMap = readFileSync(join(outDir, '_app/sitemap.xml'), 'utf8')
  for (const route of routes) {
    const checkedOn = guides.find((g) => `/${g.owner}/${g.slug}` === route).checked_on
    for (const lang of LANGS) {
      const entry = matches(siteMap, new RegExp(`<url><loc>${urlIn(lang, route).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}</loc>(.*?)</url>`, 'g'))
      assert.equal(entry.length, 1)
      assert.ok(entry[0][1].includes(`<lastmod>${checkedOn}</lastmod>`))
      for (const [hl, target] of [['en', 'en'], ['zh-CN', 'zh'], ['zh', 'zh'], ['x-default', 'en']]) {
        assert.ok(entry[0][1].includes(`<xhtml:link rel="alternate" hreflang="${hl}" href="${urlIn(target, route)}"/>`))
      }
    }
    assert.ok(!appMap.includes(route))
  }
})

test('guide examples escape literal markup, render optional FAQ, and reject invalid FAQ/identities before writing', (t) => {
  const root = createOrgSandbox(t, 'zenstory-guide-prose-', { articles: [] })
  const fixtureGuides = JSON.parse(readFileSync(join(root, 'content/guides.json'), 'utf8'))
  const [guide] = fixtureGuides
  guide.example = {
    en: 'A literal <script>alert("x")</script> & [link](https://example.com).\n\n/skill --flag "quoted"\n  keep indentation\n`code stays literal`',
    zh: '原文 <img src=x onerror="alert(1)"> 与 & 符号。\n\n第二段\n  保留缩进',
  }
  guide.faq = [{ q: { en: 'Where does `--out-dir` put <drafts> & files?', zh: '草稿保存在哪里？' }, a: { en: 'Next to the `--out-dir **x**` <b>folder</b>; see **the** [project](https://zenstory.ai/video-recap/).', zh: '在 `--out-dir` 指定的目录，见[项目页](https://zenstory.ai/video-recap)。' } }]
  writeFileSync(join(root, 'content/guides.json'), JSON.stringify(fixtureGuides))
  const out = join(root, 'output')
  runScript('build-org-pages.mjs', out, root)

  const examples = LANGS.map((lang) => {
    const html = readOutput(out, outPath(lang, `/${guide.owner}/${guide.slug}`))
    const found = matches(html, /<section class="guide-example"[^>]*>([\s\S]*?)<\/section>/g)
    assert.equal(found.length, 1)
    return found[0][1]
  })
  assert.ok(examples[0].includes('<p>A literal &lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; [link](https://example.com).</p>'))
  assert.ok(examples[0].includes('<p>/skill --flag &quot;quoted&quot;\n  keep indentation\n`code stays literal`</p>'))
  assert.ok(examples[1].includes('<p>原文 &lt;img src=x onerror=&quot;alert(1)&quot;&gt; 与 &amp; 符号。</p>'))
  assert.ok(examples[1].includes('<p>第二段\n  保留缩进</p>'))
  for (const ex of examples) assert.doesNotMatch(ex, /<(?:script|img|a|code)\b/)

  const en = readOutput(out, outPath('en', `/${guide.owner}/${guide.slug}`))
  assert.ok(en.includes('<li><a href="#faq">FAQ</a></li>') && en.includes('<h2 id="faq">FAQ</h2>'))
  assert.ok(en.includes('<h3>Where does `--out-dir` put &lt;drafts&gt; &amp; files?</h3><p>Next to the <code>--out-dir **x**</code> &lt;b&gt;folder&lt;/b&gt;; see <strong>the</strong> <a href="/video-recap">project</a>.</p>'))
  assert.ok(readOutput(out, outPath('zh', `/${guide.owner}/${guide.slug}`)).includes('<h3>草稿保存在哪里？</h3><p>在 <code>--out-dir</code> 指定的目录，见<a href="/zh/video-recap">项目页</a>。</p>'))

  const invalidFaqCases = [
    [[{ q: { en: 'Only English?' }, a: { en: 'Yes.', zh: '是。' } }], /Invalid guide FAQ/],
    [{}, /Invalid guide FAQ/],
    [[null], /Invalid guide FAQ/],
    [[{ q: { en: 'Two?', zh: '两段？' }, a: { en: 'One.\n\nTwo.', zh: '一。' } }], /Invalid guide FAQ/],
    [[{ q: { en: 'Link?', zh: '链接？' }, a: { en: 'See [x](/oh-story/missing).', zh: '见。' } }], /does not exist in en/],
  ]
  for (const [faq, pattern] of invalidFaqCases) {
    guide.faq = faq
    writeFileSync(join(root, 'content/guides.json'), JSON.stringify(fixtureGuides))
    const bad = runScript('build-org-pages.mjs', join(root, 'bad'), root, { allowFail: true })
    assert.notEqual(bad.status, 0)
    assert.match(bad.stderr, pattern)
    assert.equal(existsSync(join(root, 'bad')), false, 'no partial output')
  }
  delete guide.faq
  for (const [payload, pattern] of [
    [[{ ...guide, owner: 'unknown' }], /Invalid guide identity/],
    [[{ ...guide, slug: '../escape' }], /Invalid guide identity/],
    [[guide, guide], /Duplicate guide route/],
  ]) {
    writeFileSync(join(root, 'content/guides.json'), JSON.stringify(payload))
    const bad = runScript('build-org-pages.mjs', join(root, 'bad'), root, { allowFail: true })
    assert.notEqual(bad.status, 0)
    assert.match(bad.stderr, pattern)
    assert.equal(existsSync(join(root, 'bad')), false, 'no partial output')
  }
})

test('AI-facing project directory links the source-backed canonical pages and separates guides from workbench docs', () => {
  const directory = readFileSync(join(webRoot, 'public/llms.txt'), 'utf8')
  for (const project of projects) {
    assert.ok(directory.includes(`](https://zenstory.ai/${project.slug})`) && directory.includes(`](https://github.com/zenstory-ai/${project.repo})`))
  }
  assert.match(directory, /versioned source notes/)
  assert.match(directory, /five stage skills plus one orchestrator/)
  assert.doesNotMatch(directory, /fully playable game|Clip any video|six independent skills/i)
  assert.deepEqual(matches(directory, /^## (.+)$/gm).map((m) => m[1]), ['Projects', 'Guides', 'Glossary', 'Workbench docs', 'Optional'])
  const between = (a, b) => directory.slice(directory.indexOf(`## ${a}`), b ? directory.indexOf(`## ${b}`) : undefined)
  for (const g of glossary) assert.ok(between('Glossary', 'Workbench docs').includes(`](https://zenstory.ai/glossary/${g.slug})`))
  assert.doesNotMatch(between('Guides', 'Workbench docs'), /zenstory\.ai\/docs\//)
  assert.equal(matches(between('Workbench docs', 'Optional'), /\]\(https:\/\/zenstory\.ai\/docs\//g).length, 10)
  assert.match(between('Guides', 'Workbench docs'), /https:\/\/zenstory\.ai\/zh\//)
})

test('project pages render each language with dated, owned immutable sources and workbench alternative boundaries', () => {
  for (const project of projects) {
    assert.ok(project.sources && /^\d{4}-\d{2}-\d{2}$/.test(project.sources.checked_on))
    const sourceGroups = []
    for (const lang of LANGS) {
      const route = `/${project.slug}`
      const html = readOutput(sharedOrgOut, outPath(lang, route))
      assertHead(html, lang, route)
      const article = matches(html, /<article class="project">([\s\S]*?)<\/article>/g)[0][1]
      assert.ok(article.includes(project.sources.checked_on))
      assert.match(article, lang === 'en' ? /<h2 id="sources-h">Sources</ : /<h2 id="sources-h">来源</)
      assert.ok(project.sources[lang].length >= 2)
      const urls = []
      for (const note of project.sources[lang]) {
        assert.ok(article.includes(`<li>${richIn(lang, note)}</li>`))
        const links = matches(note, /\]\((https:\/\/[^)]+)\)/g).map((m) => m[1])
        assert.ok(links.length > 0)
        for (const source of links) {
          assertPinnedGitHubSource(source, project.github)
          assert.ok(article.includes(`href="${source}"`))
          urls.push(source)
        }
      }
      sourceGroups.push(urls.sort())
      assert.ok(article.includes(`<p>${richIn(lang, project.definition[lang])}</p>`))
      assert.ok(!article.includes(`<p>${richText(project.definition[otherLang(lang)])}</p>`))
      const software = graphOf(html).find((n) => n.codeRepository === project.github)
      assert.deepEqual([software.description, software.url, software.inLanguage], [project.definition[lang], urlIn(lang, route), LOCALE[lang]])
      if (project.slug !== 'workbench') {
        const need = html.match(/<section class="need"[\s\S]*?<\/section>/)[0]
        const offersWorkbench = need.includes(`href="${routeIn(lang, '/workbench')}"`)
        assert.equal(offersWorkbench, project.slug === 'oh-story')
        if (offersWorkbench) assert.match(need, lang === 'en' ? /novel writing only/i : /只写小说|仅限小说写作/)
      }
    }
    assert.deepEqual(sourceGroups[0], sourceGroups[1])
  }
})

test('glossary terms have pages in each language, valid relationships and traceable definitions', () => {
  const slugs = new Set(glossary.map((t) => t.slug))
  assert.equal(slugs.size, glossary.length)
  for (const slug of ['gouzi', 'taolu', 'fenji-ditu', 'daoyan-chanshu', 'dongjie-guanjianzhen']) assert.ok(slugs.has(slug))

  for (const term of glossary) {
    const owner = projects.find((p) => p.slug === term.owner)
    assert.ok(owner)
    for (const related of term.related) assert.ok(slugs.has(related))
    for (const section of [term.definition, term.in_practice]) {
      for (const lang of LANGS) assert.ok(section[lang].trim())
    }
    const sourceGroups = []
    for (const lang of LANGS) {
      const route = `/glossary/${term.slug}`
      const html = readOutput(sharedOrgOut, outPath(lang, route))
      assertHead(html, lang, route)
      const termHtml = matches(html, /<article class="term">([\s\S]*?)<\/article>/g)[0][1]
      assert.ok(termHtml.includes(`href="${routeIn(lang, `/${owner.slug}`)}"`))
      for (const related of term.related) assert.ok(termHtml.includes(`href="${routeIn(lang, `/glossary/${related}`)}"`))
      assert.equal(matches(html, /<h1\b/g).length, 1)
      assert.ok(html.includes(lang === 'en' ? `<h1 lang="zh-CN">${term.term}</h1>` : `<h1>${term.term}</h1>`))
      assert.ok(termHtml.includes(`<p>${richIn(lang, term.definition[lang])}</p>`))
      assert.ok(!termHtml.includes(`<p>${richText(term.definition[otherLang(lang)])}</p>`))
      const def = graphOf(html).find((n) => n['@type'] === 'DefinedTerm')
      assert.deepEqual([def.name, def.url, def.description], [term.term, urlIn(lang, route), term.definition[lang]])
      const links = matches(term.in_practice[lang], /\]\((https:\/\/[^)]+)\)/g).map((m) => m[1])
      const guideLinks = links.filter((l) => l.startsWith('https://zenstory.ai/'))
      assert.ok(guideLinks.length <= 1)
      assert.deepEqual(guideLinks, matches(term.in_practice[otherLang(lang)], /\]\((https:\/\/zenstory\.ai\/[^)]+)\)/g).map((m) => m[1]))
      for (const link of guideLinks) assert.ok(existsSync(join(sharedOrgOut, outPath(lang, new URL(link).pathname), 'index.html')))
      const sources = links.filter((l) => !guideLinks.includes(l))
      assert.ok(sources.length > 0)
      sourceGroups.push(sources.sort())
      for (const source of sources) {
        assertPinnedGitHubSource(source, owner.github)
        assert.ok(termHtml.includes(`href="${source}"`))
      }
    }
    assert.deepEqual(sourceGroups[0], sourceGroups[1])
  }
})

test('organization generator writes every route in both languages, an apex homepage and a Chinese homepage', () => {
  for (const route of ['projects', ...projects.map((p) => p.slug), 'guides', 'glossary', ...glossary.map((t) => `glossary/${t.slug}`)]) {
    assert.match(readOutput(sharedOrgOut, route), /<!doctype html>/i)
    assert.match(readOutput(sharedOrgOut, `zh/${route}`), /<!doctype html>/i)
  }

  const workbench = readOutput(sharedOrgOut, 'workbench')
  assert.match(workbench, /as a service at app\.zenstory\.ai/)
  assert.doesNotMatch(workbench, /也提供 app\.zenstory\.ai 的在线服务|as a service at zenstory\.ai|也提供 zenstory\.ai 的在线服务/)
  assert.match(readOutput(sharedOrgOut, 'zh/workbench'), /也提供 app\.zenstory\.ai 的在线服务/)
  assert.match(workbench, /<a class="btn ghost" href="\/docs">Workbench docs/)
  assert.match(workbench, /<li><a href="\/docs">Workbench docs<\/a><\/li>/)
  assert.match(readOutput(sharedOrgOut, 'zh/workbench'), /<a class="btn ghost" href="\/docs">工作台文档/)

  for (const [lang, file] of [['en', 'org-home'], ['zh', 'zh']]) {
    const homepage = readOutput(sharedOrgOut, file)
    assertHead(homepage, lang, '/')
    assert.match(homepage, /<h1>[^<]+<br><em>[^<]+<\/em><\/h1>/)
    assert.match(homepage, lang === 'en' ? /Write novels with AI/ : /用开源 AI 工具写小说、改编/)
    assert.match(homepage, lang === 'en' ? /<p class="lede">[^<]*footage[^<]*recap/ : /<p class="lede">[^<]*视频素材[^<]*解说/)
    assert.match(homepage, new RegExp(`href="https://app\\.zenstory\\.ai/register\\?lang=${lang}&amp;source=org_home_tools">`))
    assert.match(homepage, new RegExp(`<a class="nav-app" href="https://app\\.zenstory\\.ai/login\\?lang=${lang}&amp;source=org_header">`))
    assert.doesNotMatch(homepage, /href="https:\/\/app\.zenstory\.ai\/?"/)
    assert.match(homepage, lang === 'en' ? /Choose your creative tools/i : /选择创作工具/)
    assert.match(homepage, lang === 'en' ? /Source on GitHub/ : /GitHub 源码/)
    assert.deepEqual(matches(homepage, /<article class="tool-choice" id="tool-([a-z-]+)">/g).map((m) => m[1]), projects.map((p) => p.slug))
    assert.match(homepage, /document\.cookie='zs_lang='\+\(a\.getAttribute\('hreflang'\)==='en'\?'en':'zh'\)/)
    const siteNav = matches(homepage, /<nav aria-label="(?:Site|站点)">([\s\S]*?)<\/nav>/g)[0][1]
    assert.deepEqual(matches(siteNav, /href="([^"]+)"/g).map((m) => m[1]), [routeIn(lang, '/projects'), routeIn(lang, '/guides'), org.github])
    for (const project of projects) {
      assert.ok(homepage.includes(`href="${routeIn(lang, `/${project.slug}`)}"`) && homepage.includes(`href="${project.github}"`))
    }
    const graph = graphOf(homepage)
    assert.ok(graph.some((n) => n['@type'] === 'Organization' && n.url === 'https://zenstory.ai'))
    assert.ok(graph.some((n) => n['@type'] === 'WebSite' && n.url === 'https://zenstory.ai' && n.inLanguage === LOCALE[lang]))
    assert.ok(!graph.some((n) => n['@type'] === 'SoftwareApplication'))
  }

  for (const route of ['projects', ...projects.map((p) => p.slug)]) {
    const html = readOutput(sharedOrgOut, route)
    if (/\bGitHub stars\b|\d[\d,]* ★/.test(html)) assert.match(html, new RegExp(org.proof.as_of))
  }
})

test('docs pages sit on the organization shell with resolved links, canonical app entrypoints, and fail-closed validation', (t) => {
  for (const route of ['docs', 'docs/getting-started/quick-start']) {
    const html = readOutput(sharedDocsOut, route)
    const canonical = `https://zenstory.ai/${route}`
    assert.match(html, /^<!doctype html>\n<html lang="zh-CN" data-lang="zh">/)
    assert.equal(matches(html, /<link\b(?=[^>]*\brel=["']canonical["'])[^>]*>/gi).length, 1)
    assert.ok(html.includes(`<link rel="canonical" href="${canonical}">`))
    assert.doesNotMatch(html, /hreflang="x-default"|<script\b[^>]*type="module"/i)
    assert.equal(matches(html, /<meta\b(?=[^>]*\bproperty=["']og:url["'])[^>]*>/gi).length, 1)
    assert.ok(html.includes(`<meta property="og:url" content="${canonical}">`))
    assert.equal(matches(html, /<script\b(?=[^>]*\btype=["']application\/ld\+json["'])[^>]*>[\s\S]*?<\/script>/gi).length, 1)
    assert.match(html, /<header class="top">[\s\S]*<nav class="docs-side"[\s\S]*<footer class="bottom">/)
    assert.doesNotMatch(html, /href="[^"]*\.md[^"]*"|<pre>/)
    assert.match(html, /<section class="prose" id="zh" lang="zh-CN">/)
    assert.match(html, /<section class="prose" id="en" lang="en">\s*<h2\b/)
    assert.match(html, /<a href="#en" lang="en" hreflang="en">EN<\/a>/)
    assert.match(html, /<a href="#zh" lang="zh-CN" hreflang="zh-CN" aria-current="true">中文<\/a>/)
    assert.ok(html.includes('href="https://app.zenstory.ai/dashboard"') && html.includes('href="/zh/workbench"'))
    const head = html.slice(0, html.indexOf('</head>'))
    assert.doesNotMatch(head, /SoftwareApplication|https:\/\/app\.zenstory\.ai|stale\.example|zenstory 文档|zenstory帮助文档/i)
    assert.match(head, /<title>[^<·]*\| ZenStory Workbench<\/title>/)
    const graph = graphOf(html)
    assert.deepEqual(graph.map((n) => n['@type']), ['Organization', 'WebSite', 'TechArticle'])
    assert.equal(graph[2].url, canonical)
  }

  const docsPages = readdirSync(join(sharedDocsOut, 'docs'), { recursive: true }).filter((f) => f.endsWith('index.html'))
  assert.equal(docsPages.length, 24)
  for (const file of docsPages) {
    const html = readFileSync(join(sharedDocsOut, 'docs', file), 'utf8')
    assert.equal(matches(html, /<h1\b/g).length, 1)
    assert.doesNotMatch(html, /<pre>/)
    assert.doesNotMatch(html.match(/<meta name="description" content="([^"]*)"/)[1], /\]\(|\(https?:\/\//)
    const englishArticle = html.split('<section class="prose" id="en" lang="en">')[1]?.split('</section>')[0]
    assert.ok(englishArticle)
    for (const [, href] of englishArticle.matchAll(/href="([^"#]*(?:\/docs)(?:\/[^"#]*)?)"/g)) assert.fail(`docs/${file}: English link loses language: ${href}`)
    if (html.includes('id="en"')) assert.match(html.slice(html.indexOf('<section class="prose" id="en"')), /^<section class="prose" id="en" lang="en">\s*<h2\b/)
  }

  const index = readOutput(sharedDocsOut, 'docs')
  assert.ok(index.includes('href="/docs/reference/faq"') && index.includes('href="/docs/getting-started/installation"'))
  assert.ok(readOutput(sharedDocsOut, 'docs/getting-started/quick-start').includes('<li><a href="/docs/getting-started/quick-start" aria-current="page">'))
  assert.ok(readOutput(sharedDocsOut, 'docs/reference/faq').includes('href="/docs/user-guide/interface-overview"'))

  const installHtml = readOutput(sharedDocsOut, 'docs/getting-started/installation')
  for (const route of ['register', 'login', 'forgot-password']) assert.ok(installHtml.includes(`href="https://app.zenstory.ai/${route}"`))
  assert.doesNotMatch(installHtml, /https:\/\/zenstory\.ai\/(?:register|login|forgot-password)/)

  // Fail closed on a broken doc link
  const root = mkdtempSync(join(tmpdir(), 'zenstory-broken-doc-link-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  mkdirSync(join(root, 'scripts'))
  mkdirSync(join(root, 'src/data'), { recursive: true })
  cpSync(join(webRoot, 'content'), join(root, 'content'), { recursive: true })
  cpSync(join(webRoot, 'docs'), join(root, 'docs'), { recursive: true })
  cpSync(join(webRoot, 'src/data/docsNavigation.ts'), join(root, 'src/data/docsNavigation.ts'))
  symlinkSync(join(webRoot, 'node_modules'), join(root, 'node_modules'), 'dir')
  for (const file of ['build-docs-pages.mjs', 'site-shell.mjs']) cpSync(join(scriptsDir, file), join(root, 'scripts', file))
  writeFileSync(join(root, 'docs/reference/faq.md'), `${readFileSync(join(root, 'docs/reference/faq.md'), 'utf8')}\n\n[missing](../user-guide/does-not-exist.md)\n`)
  const result = runScript('build-docs-pages.mjs', join(root, 'output'), root, { allowFail: true })
  assert.notEqual(result.status, 0)
  assert.match(result.stderr, /does-not-exist, which is not a docs page/)
})
