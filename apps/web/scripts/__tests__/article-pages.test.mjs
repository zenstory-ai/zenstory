import assert from 'node:assert/strict'
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { finalizeSite } from '../build-site-layout.mjs'
import {
  LANGS, createOrgSandbox, escapeHtml, graphOf, loadContent, matches,
  readOutput, routeIn, runScript, urlIn, webRoot,
} from './helpers.mjs'

const build = (root, allowFail = false) => {
  const out = join(root, 'output')
  return { out, result: runScript('build-org-pages.mjs', out, root, { allowFail }) }
}

const section = (id, zh, en) => ({ id, heading: { zh: `小节 ${id}`, ...(en ? { en: `Section ${id}` } : {}) }, body: { zh, ...(en ? { en } : {}) } })
const fixtureBilingual = {
  owner: 'oh-story', slug: 'fixture-chapter-hooks', langs: ['zh', 'en'],
  published_on: '2026-09-20', updated_on: '2026-09-23',
  title: { zh: '网文断章技巧：章尾钩子怎么留', en: 'Chapter-ending hooks for web serials' },
  seo_title: { zh: '网文断章技巧：章尾钩子怎么留', en: 'Chapter-ending hooks for web serials' },
  description: { zh: '章尾钩子的几种留法与取舍。', en: 'How to end a serial chapter so readers open the next one.' },
  answer: { zh: '章尾留一个**具体**的未完成动作。', en: 'End on one **specific** unfinished action.' },
  sections: [
    section('types', '| 类型 | 做法 |\n|---|---|\n| 危机 | 危险刚到 |\n| 悬念 | 问题刚问出 |\n\n- 第一条\n- 第二条\n\n- [ ] 可复制的检查项\n- [ ] 第二项\n\n### 小标题\n\n> 原创示例第一段。\n> 原创示例第二段。', '| Type | Move |\n|---|---|\n| Threat | Danger arrives |\n\n1. First\n2. Second'),
    section('links', '见[长篇连贯指南](/oh-story/long-novel-continuity)，以及[纯中文页](/oh-story/fixture-zh-only)、[钩子](https://zenstory.ai/glossary/gouzi/)。代码 `**不加粗** [不是链接](/nope)` 原样显示。', 'See the [continuity guide](https://zenstory.ai/oh-story/long-novel-continuity). Code `**literal**` stays.'),
  ],
  faq: [{ q: { zh: '每章都要留钩子吗？', en: 'Does every chapter need a hook?' }, a: { zh: '要有推进。', en: 'It needs movement.' } }],
  skill: { name: 'story-long-write', text: { zh: '用 `/story-long-write` 写下一章。', en: 'Use `/story-long-write` for the next chapter.' } },
  related: ['/oh-story/long-novel-continuity', '/glossary/gouzi', '/oh-story/fixture-zh-only'],
}
const fixtureZhOnly = {
  owner: 'oh-story', slug: 'fixture-zh-only', langs: ['zh'],
  published_on: '2026-09-23', updated_on: '2026-09-23',
  title: { zh: '纯中文技法页' }, seo_title: { zh: '纯中文技法页' }, description: { zh: '只有中文版的技法页。' },
  answer: { zh: '先回答问题。' },
  sections: [section('one', '正文一。'), section('two', '正文二，链接到[双语页](/oh-story/fixture-chapter-hooks)。')],
  skill: { name: 'story-long-write', text: { zh: '用 skill 来做。' } },
  related: ['/oh-story/fixture-chapter-hooks'],
}

test('craft articles render free-form sections, one language per URL, and Chinese-only pages without a hreflang pair', (t) => {
  const { out } = build(createOrgSandbox(t, 'zenstory-articles-', { articles: [fixtureBilingual, fixtureZhOnly] }))
  const bilingualRoute = '/oh-story/fixture-chapter-hooks'
  const zhOnlyRoute = '/oh-story/fixture-zh-only'

  for (const lang of LANGS) {
    const html = readOutput(out, routeIn(lang, bilingualRoute).slice(1))
    const a = fixtureBilingual
    assert.match(html, new RegExp(`<html lang="${lang === 'zh' ? 'zh-CN' : 'en'}" data-lang="${lang}">`))
    assert.ok(html.includes(`<title>${escapeHtml(a.seo_title[lang])} | ZenStory AI</title>`))
    assert.ok(html.includes(`<meta name="description" content="${escapeHtml(a.description[lang])}">`))
    assert.ok(html.includes(`<link rel="canonical" href="${urlIn(lang, bilingualRoute)}">`))
    for (const [hreflang, target] of [['en', 'en'], ['zh-CN', 'zh'], ['zh', 'zh'], ['x-default', 'en']]) {
      assert.ok(html.includes(`<link rel="alternate" hreflang="${hreflang}" href="${urlIn(target, bilingualRoute)}">`))
    }
    assert.equal(matches(html, /<h1\b/g).length, 1)
    assert.ok(html.includes(`<h1>${escapeHtml(a.title[lang])}</h1>`))
    assert.ok(html.includes(lang === 'zh' ? '<strong>具体</strong>' : '<strong>specific</strong>'))
    for (const s of a.sections) assert.ok(html.includes(`<h2 id="${s.id}">${escapeHtml(s.heading[lang])}</h2>`))
    for (const id of ['types', 'links', 'faq', 'use-the-skill', 'related']) assert.ok(html.includes(`<li><a href="#${id}">`))
    assert.match(html, /<div class="table-wrap" role="region" tabindex="0" aria-label="[^"]+"><table><thead><tr><th scope="col">/)
    assert.ok(html.includes('href="https://github.com/zenstory-ai/oh-story-claudecode/tree/main/skills/story-long-write"'))
    const graph = graphOf(html)
    assert.deepEqual(graph.map((n) => n['@type']), ['Organization', 'Article', 'BreadcrumbList'])
    assert.deepEqual([graph[1].url, graph[1].datePublished, graph[1].dateModified, graph[1].headline], [urlIn(lang, bilingualRoute), a.published_on, a.updated_on, a.title[lang]])
    assert.equal(html.split(a.updated_on).length - 1, 2)
  }

  const zh = readOutput(out, routeIn('zh', bilingualRoute).slice(1))
  for (const snippet of [
    '<ul><li>第一条</li><li>第二条</li></ul>', '<h3>小标题</h3>',
    '<ul class="checklist"><li>可复制的检查项</li><li>第二项</li></ul>',
    '<blockquote><p>原创示例第一段。</p><p>原创示例第二段。</p></blockquote>',
    'href="/zh/oh-story/long-novel-continuity"', `href="/zh${zhOnlyRoute}"`,
    'href="/zh/glossary/gouzi"', '<code>**不加粗** [不是链接](/nope)</code>',
  ]) assert.ok(zh.includes(snippet))

  const en = readOutput(out, bilingualRoute.slice(1))
  for (const snippet of [
    '<a href="/oh-story/long-novel-continuity">continuity guide</a>',
    '<code>**literal**</code>', '<span lang="zh-CN">钩子</span> — ', '<ol><li>First</li><li>Second</li></ol>',
  ]) assert.ok(en.includes(snippet))
  assert.ok(!en.includes(zhOnlyRoute))

  assert.equal(existsSync(join(out, zhOnlyRoute.slice(1), 'index.html')), false)
  const only = readOutput(out, routeIn('zh', zhOnlyRoute).slice(1))
  assert.ok(only.includes(`<link rel="canonical" href="${urlIn('zh', zhOnlyRoute)}">`))
  assert.doesNotMatch(only, /<link rel="alternate" hreflang=|og:locale:alternate/)
  assert.ok(only.includes('<a href="/oh-story" lang="en" hreflang="en">EN</a>') && only.includes(`href="/zh${bilingualRoute}"`))

  for (const lang of LANGS) {
    for (const hub of ['/guides/plot-and-outline', '/guides']) {
      const html = readOutput(out, routeIn(lang, hub).slice(1))
      assert.ok(html.includes(`href="${routeIn(lang, bilingualRoute)}"`))
      assert.equal(html.includes(`href="${routeIn(lang, zhOnlyRoute)}"`), lang === 'zh')
    }
  }

  writeFileSync(join(out, 'index.html'), readFileSync(join(webRoot, 'index.html'), 'utf8'))
  finalizeSite(out)
  const siteMap = readFileSync(join(out, '_site/sitemap.xml'), 'utf8')
  const entry = (url) => matches(siteMap, new RegExp(`<url><loc>${url.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}</loc>(.*?)</url>`, 'g'))
  for (const lang of LANGS) {
    const [found] = entry(urlIn(lang, bilingualRoute))
    assert.ok(found?.[1].includes(`hreflang="zh" href="${urlIn('zh', bilingualRoute)}"`) && found?.[1].includes(`<lastmod>${fixtureBilingual.updated_on}</lastmod>`))
  }
  assert.equal(entry(urlIn('zh', zhOnlyRoute))[0]?.[1], `<lastmod>${fixtureZhOnly.updated_on}</lastmod>`)
  assert.equal(entry(urlIn('en', zhOnlyRoute)).length, 0)
})

test('published craft articles are listed in llms.txt and render in every language they declare', (t) => {
  const articles = loadContent('articles')
  const directory = readFileSync(join(webRoot, 'public/llms.txt'), 'utf8')
  const { out } = build(createOrgSandbox(t, 'zenstory-articles-'))
  for (const a of articles) {
    const route = `/${a.owner}/${a.slug}`
    const bilingual = a.langs.includes('en')
    assert.ok(directory.includes(`](${urlIn(bilingual ? 'en' : 'zh', route)})`))
    for (const lang of LANGS) {
      assert.equal(existsSync(join(out, routeIn(lang, route).slice(1), 'index.html')), a.langs.includes(lang))
      if (!a.langs.includes(lang)) continue
      const html = readOutput(out, routeIn(lang, route).slice(1))
      assert.ok(html.includes(`<link rel="canonical" href="${urlIn(lang, route)}">`))
      assert.equal(matches(html, /<link rel="alternate" hreflang=/g).length, bilingual ? 4 : 0)
      if (!bilingual) assert.ok(html.includes(`<a href="/${a.owner}" lang="en" hreflang="en">EN</a>`))
      assert.equal(matches(html, /<h1\b/g).length, 1)
      assert.ok(html.includes(`<title>${escapeHtml(a.seo_title[lang].replace(/\s*[｜|]\s*ZenStory(?: AI)?\s*$/, ''))} | ZenStory AI</title>`))
      assert.equal(matches(html.match(/<title>[^<]*<\/title>/)[0], /ZenStory/g).length, 1)
      const ids = matches(html, /\sid="([^"]+)"/g).map((m) => m[1])
      assert.equal(ids.length, new Set(ids).size)
      for (const [, target] of matches(html, /href="#([^"]+)"/g)) assert.ok(ids.includes(target))
      assert.deepEqual(graphOf(html).map((n) => n['@type']), ['Organization', 'Article', 'BreadcrumbList'])
      if (lang === 'zh') {
        const body = html.slice(html.indexOf('<body>')).replace(/<div class="lang-switch"[\s\S]*?<\/div>/, '')
        for (const [, href] of [...matches(body, /href="(\/[^"]*)"/g), ...matches(body, /href="https:\/\/zenstory\.ai(\/[^"]*)"/g)]) {
          assert.ok(/^\/(?:zh(?:\/|$)|docs(?:\/|$)|privacy-policy|terms-of-service|llms\.txt|brand\/|org\/|favicon\.svg)/.test(href))
        }
      }
    }
  }
  writeFileSync(join(out, 'index.html'), readFileSync(join(webRoot, 'index.html'), 'utf8'))
  finalizeSite(out)
  const siteMap = readFileSync(join(out, '_site/sitemap.xml'), 'utf8')
  for (const a of articles) {
    for (const lang of a.langs) assert.ok(siteMap.includes(`<loc>${urlIn(lang, `/${a.owner}/${a.slug}`)}</loc><lastmod>${a.updated_on}</lastmod>`))
  }
})

test('invalid craft articles fail the build before any page is written', (t) => {
  const valid = { ...fixtureZhOnly, related: [] }
  const englishLinksChineseOnly = { ...fixtureBilingual, related: [], sections: [section('one', '正文。', 'See [the zh-only page](/oh-story/fixture-zh-only).'), section('two', '正文。', 'Body.')] }
  const cases = [
    [{ ...valid, slug: '../escape' }, /Invalid article identity/],
    [{ ...valid, owner: 'unknown' }, /Invalid article identity/],
    [{ ...valid, slug: 'long-novel-continuity' }, /Duplicate article route/],
    [{ ...valid, langs: ['en'] }, /Invalid article languages/],
    [{ ...valid, updated_on: '2026-09-01' }, /Invalid article dates/],
    [{ ...valid, seo_title: { zh: '这是一个明显超过三十个字符预算的非常非常长的页面标题会被搜索结果截断' } }, /seo_title\.zh exceeds 30/],
    [{ ...valid, sections: [section('one', '正文。'), section('faq', '保留 id。')] }, /Invalid article section ids/],
    [{ ...valid, related: ['/oh-story/does-not-exist'] }, /unknown related page/],
    [{ ...valid, sections: [section('one', '- 列表\n不是列表'), section('two', '正文。')] }, /Mixed list block/],
    [{ ...valid, sections: [section('one', '链接[不存在](/oh-story/missing)。'), section('two', '正文。')] }, /does not exist in zh/],
    [{ ...valid, sections: [section('one', '| a | b |\n|---|---|\n| 1 |'), section('two', '正文。')] }, /Malformed table|Ragged table/],
    [{ ...valid, sections: [section('one', '引言：\n- 列表少了空行'), section('two', '正文。')] }, /Block markup inside a paragraph/],
    [{ ...valid, sections: [section('one', '见[旧页](https://zenstory.ai/oh-story/missing)。'), section('two', '正文。')] }, /does not exist in zh/],
    [{ ...valid, sections: [section('main', '正文。'), section('two', '正文。')] }, /Invalid article section ids/],
    [{ ...valid, sections: [section('one', '正文。'), section('two', '正文。')], related: ['/oh-story/fixture-zh-only'] }, /lists itself or an untitled page/],
    [[englishLinksChineseOnly, valid], /does not exist in en/],
  ]
  const root = createOrgSandbox(t, 'zenstory-articles-bad-', { articles: [] })
  for (const [article, pattern] of cases) {
    writeFileSync(join(root, 'content/articles.json'), JSON.stringify(Array.isArray(article) ? article : [article]))
    const { out, result } = build(root, true)
    assert.notEqual(result.status, 0)
    assert.match(result.stderr, pattern)
    assert.equal(existsSync(out), false)
  }
})
