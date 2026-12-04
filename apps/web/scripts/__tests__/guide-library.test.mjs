import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test, { after, before } from 'node:test'
import { vercelConfig } from '../build-site-layout.mjs'
import { LANGS, graphOf, loadContent, outPath, readOutput, routeIn, runScript, webRoot } from './helpers.mjs'

const guides = loadContent('guides')
const articles = loadContent('articles')
const topics = loadContent('guide-topics')
const redirects = loadContent('guide-redirects')
const reading = [...guides, ...articles]
const routeOf = (item) => `/${item.owner}/${item.slug}`
const OWNED_METHOD_SOURCE = /^https:\/\/github\.com\/zenstory-ai\/[^/]+\/blob\/[a-f0-9]{40}\/(?:packages\/knowledge\/[^/]+\/)?skills\/[^/]+\/(?:SKILL\.md|references\/.+\.(?:md|py|sh)|scripts\/.+\.py|assets\/.+\.md)$/
const OFFICIAL_METHOD_SOURCES = new Set([
  'https://kling.ai/quickstart/image-to-video-guide',
  'https://kling.ai/quickstart/klingai-video-3-model-user-guide',
  'https://ffmpeg.org/ffprobe.html',
  'https://ffmpeg.org/ffmpeg-filters.html#tonemap',
  'https://ffmpeg.org/ffmpeg-filters.html#zscale',
  'https://ffmpeg.org/ffmpeg-filters.html#setparams',
  'https://ffmpeg.org/ffmpeg-filters.html#fps',
  'https://github.com/FFmpeg/FFmpeg/blob/98e92563a3b60dbf6d370fd3491d7f896398e4c1/libavfilter/colorspace.h',
  'https://github.com/FFmpeg/FFmpeg/blob/98e92563a3b60dbf6d370fd3491d7f896398e4c1/libavfilter/colorspace.c',
])
const sourceUrlAllowed = (url) => OWNED_METHOD_SOURCE.test(url) || OFFICIAL_METHOD_SOURCES.has(url)
const articleSourcesAreValid = (sources) => sources?.some((s) => OWNED_METHOD_SOURCE.test(s.url)) && sources.every((s) => sourceUrlAllowed(s.url))

let out
before(() => {
  out = mkdtempSync(join(tmpdir(), 'zenstory-library-'))
  runScript('build-org-pages.mjs', out)
})
after(() => rmSync(out, { recursive: true, force: true }))

test('published articles link immutable specialist skill files, have explicit task categories, and obey source policy', () => {
  const ids = new Set(topics.map((t) => t.slug))
  const repos = { 'oh-story': 'oh-story-claudecode', 'drama-skills': 'drama-skills', 'novel-to-game': 'novel-to-game', 'video-recap': 'video-recap-skills', dsh: 'oh-story-dsh' }
  const skills = {
    'oh-story': ['story-setup', 'story-import', 'story-long-write', 'story-short-write', 'story-long-analyze', 'story-review', 'story-deslop', 'story-cover', 'story-long-scan', 'story-short-scan', 'story-short-analyze'],
    'drama-skills': ['short-drama', 'short-drama-develop', 'short-drama-write', 'short-drama-novel-analyze', 'short-drama-image-prompts', 'short-drama-video-prompts', 'short-drama-storyboard', 'short-drama-review', 'short-drama-edit', 'short-drama-assets', 'short-drama-produce'],
    'novel-to-game': ['novel-to-game', 'game-concept', 'game-world-design', 'game-build', 'game-qa', 'game-art-direction', 'novel-game-analyze'],
    'video-recap': ['video-recap', 'video-script', 'video-cut', 'video-assemble', 'video-voiceover', 'video-understanding', 'video-reference'],
    dsh: ['novel-to-game'],
  }
  for (const item of reading) assert.ok(ids.has(item.topic), `${item.slug}: missing task assignment`)
  for (const lang of LANGS) {
    const titles = reading.filter((i) => !i.langs || i.langs.includes(lang)).map((i) => i.title[lang].toLocaleLowerCase().trim())
    assert.equal(titles.length, new Set(titles).size, `${lang}: duplicated reader question`)
  }
  for (const article of articles) {
    assert.ok(skills[article.owner].includes(article.skill.name), `${article.slug}: invalid skill`)
    const prefix = article.owner === 'dsh' ? 'packages/knowledge/novel-to-game/' : ''
    assert.match(article.skill.url, new RegExp(`^https://github.com/zenstory-ai/${repos[article.owner]}/blob/[a-f0-9]{40}/${prefix}skills/${article.skill.name}/SKILL\\.md$`))
    assert.ok(article.sources?.length && articleSourcesAreValid(article.sources), `${article.slug}: invalid method sources`)
  }

  const owned = 'https://github.com/zenstory-ai/video-recap-skills/blob/0123456789abcdef0123456789abcdef01234567/skills/video-assemble/SKILL.md'
  const accepted = [owned, ...OFFICIAL_METHOD_SOURCES]
  const rejected = [
    'http://ffmpeg.org/ffprobe.html', 'https://www.ffmpeg.org/ffprobe.html', 'https://ffmpeg.org.evil.example/ffprobe.html',
    'https://ffmpeg.org@evil.example/ffprobe.html', 'https://ffmpeg.org/ffprobe.html?format=json', 'https://ffmpeg.org/ffmpeg-filters.html#scale',
    'https://ffmpeg.org/ffmpeg-filters.html#fps?rate=30', 'https://ffmpeg.org/ffmpeg-filters.html#fps_002c-minterpolate', 'https://ffmpeg.org/ffmpeg-filters.html',
    'https://github.com/zenstory-ai/video-recap-skills/blob/main/skills/video-assemble/SKILL.md',
    'https://github.com/FFmpeg/FFmpeg/blob/master/libavfilter/colorspace.h',
    'https://github.com/FFmpeg/FFmpeg/blob/0000000000000000000000000000000000000000/libavfilter/colorspace.h',
    'https://github.com/FFmpeg/FFmpeg/blob/98e92563a3b60dbf6d370fd3491d7f896398e4c1/libavfilter/vf_zscale.c',
    'https://github.com/FFmpeg/FFmpeg/blob/98e92563a3b60dbf6d370fd3491d7f896398e4c1/libavfilter/colorspace.h?raw=1',
    'https://github.com/FFmpeg/FFmpeg/blob/98e92563a3b60dbf6d370fd3491d7f896398e4c1/libavfilter/colorspace.h#L27',
    'https://github.com/FFmpeg-lookalike/FFmpeg/blob/98e92563a3b60dbf6d370fd3491d7f896398e4c1/libavfilter/colorspace.h',
    '', 'https://example.com/ffprobe.html', 'https://kling.ai/quickstart/text-to-video-prompt-guide',
    'http://kling.ai/quickstart/image-to-video-guide', 'https://kling.ai.evil.example/quickstart/image-to-video-guide',
    'https://www.kling.ai/quickstart/image-to-video-guide', 'https://kling.ai/quickstart/image-to-video-guide?ref=article',
    'https://kling.ai/quickstart/klingai-video-3-model-user-guide#pricing', 'javascript:alert(1)',
  ]
  for (const url of accepted) assert.equal(sourceUrlAllowed(url), true, url)
  for (const url of rejected) assert.equal(sourceUrlAllowed(url), false, url)
  assert.equal(articleSourcesAreValid([...OFFICIAL_METHOD_SOURCES].map((url) => ({ url }))), false)
  assert.equal(articleSourcesAreValid(accepted.map((url) => ({ url }))), true)
})

test('every article belongs to one paginated category; home stays bounded; merged links leave the catalog', () => {
  const directory = readFileSync(join(webRoot, 'public/llms.txt'), 'utf8')
  const routes = new Set(reading.map(routeOf))
  for (const lang of LANGS) {
    const home = readOutput(out, outPath(lang, '/'))
    const index = readOutput(out, outPath(lang, '/guides'))
    assert.ok(home.length < 80000)
    assert.ok(index.includes('data-guide-search hidden') && index.includes('data-search-results hidden'))
    for (const topic of topics) {
      const expected = reading.filter((i) => i.topic === topic.slug && (!i.langs || i.langs.includes(lang)))
      const count = Math.max(1, Math.ceil(expected.length / 24))
      const actual = []
      assert.ok(index.includes(`href="${routeIn(lang, `/guides/${topic.slug}`)}"`))
      for (let page = 1; page <= count; page++) {
        const route = `/guides/${topic.slug}${page > 1 ? `/page/${page}` : ''}`
        const html = readOutput(out, outPath(lang, route))
        assert.ok(html.includes(`<link rel="canonical" href="https://zenstory.ai${routeIn(lang, route)}">`))
        const links = graphOf(html)[1].itemListElement
        assert.ok(links.length <= 24)
        actual.push(...links.map((e) => e.url.replace(`https://zenstory.ai${lang === 'zh' ? '/zh' : ''}`, '')))
        if (page < count) assert.ok(html.includes(`href="${routeIn(lang, `/guides/${topic.slug}/page/${page + 1}`)}" rel="next"`))
        if (page > 1) assert.ok(html.includes('rel="prev"'))
      }
      assert.deepEqual(new Set(actual), new Set(expected.map(routeOf)))
      assert.equal(actual.length, expected.length)
    }
    for (const article of articles.filter((i) => i.langs.includes(lang))) {
      const html = readOutput(out, outPath(lang, routeOf(article)))
      assert.ok(html.includes(`href="${article.skill.url}"`))
      for (const source of article.sources) assert.ok(sourceUrlAllowed(source.url) && html.includes(`href="${source.url}"`))
    }
  }
  for (const [source, target] of Object.entries(redirects)) {
    assert.ok(!routes.has(source) && routes.has(target))
    for (const lang of LANGS) {
      assert.ok(!existsSync(join(out, outPath(lang, source), 'index.html')))
      const rule = vercelConfig.redirects.find((e) => e.source === routeIn(lang, source))
      assert.equal(rule.destination, `https://zenstory.ai${routeIn(lang, target)}`)
      assert.equal(rule.permanent, true)
    }
    assert.ok(!directory.includes(`](https://zenstory.ai${source})`))
  }
  for (const item of reading) assert.ok(directory.includes(`](https://zenstory.ai${routeOf(item)})`))
})

test('guides index layers, workflow chains, skill provenance, TOC disclosure, glossary links, and skill grouping stay consistent', () => {
  const glossary = loadContent('glossary')
  const labels = loadContent('skill-labels')
  const published = new Set(reading.map(routeOf))
  assert.ok(glossary.filter((g) => g.how_to).length >= 10)
  const flowOf = { 'oh-story': 'first-chapter', 'drama-skills': 'first-short-drama', 'novel-to-game': 'first-game', 'video-recap': 'footage-recap' }

  for (const lang of LANGS) {
    const index = readOutput(out, outPath(lang, '/guides'))
    assert.match(index, /<body data-page="guides">/)
    assert.doesNotMatch(index, /class="layer-step"/)
    const layers = ['get-started', 'learning-paths', 'browse-topics', 'revise-and-look-up'].map((id) => index.indexOf(`<h2 id="${id}">`))
    assert.ok(layers.every((at, i) => at > 0 && (i === 0 || at > layers[i - 1])))
    for (const topic of topics) assert.ok(index.includes(`<a href="${routeIn(lang, `/guides/${topic.slug}`)}"><span class="task-name">`))

    const flows = [...index.matchAll(/<div class="learning-path" id="path-([a-z-]+)">([\s\S]*?)<\/ol><\/div>/g)]
    assert.deepEqual(flows.map((m) => m[1]), ['first-chapter', 'first-short-drama', 'first-game', 'footage-recap'])
    for (const [, id, flow] of flows) {
      const steps = [...flow.matchAll(/<li><a href="([^"]+)">[\s\S]*?<\/a><code class="step-skill">([a-z0-9-]+)<\/code><\/li>/g)]
      assert.equal(steps.length, 4)
      steps.forEach(([, href], i) => {
        const html = readFileSync(join(out, href, 'index.html'), 'utf8')
        assert.ok(html.includes(`<a href="${routeIn(lang, '/guides')}#path-${id}">`))
        assert.ok(html.includes(lang === 'zh' ? `第 ${i + 1}/4 步` : `step ${i + 1} of 4`))
        assert.equal(html.match(/<nav class="path-next"[\s\S]*?<a href="([^"]+)">/)?.[1], i < 3 ? steps[i + 1][1] : `${routeIn(lang, '/guides')}#learning-paths`)
      })
    }

    // Glossary reference boundary
    const home = readOutput(out, outPath(lang, '/'))
    assert.doesNotMatch(home.match(/<nav aria-label="(?:Site|站点)">[\s\S]*?<\/nav>/)[0], /glossary/)
    assert.match(home.match(/<footer[\s\S]*<\/footer>/)[0], new RegExp(`href="${routeIn(lang, '/glossary')}"`))
    for (const g of glossary) {
      assert.ok(index.includes(`href="${routeIn(lang, `/glossary/${g.slug}`)}"`))
      if (!g.how_to) continue
      assert.ok(published.has(g.how_to))
      assert.match(readOutput(out, outPath(lang, `/glossary/${g.slug}`)), new RegExp(`<p class="term-howto">[\\s\\S]*?href="${routeIn(lang, g.how_to)}"`))
    }

    // Project craft tiles
    for (const [slug, flow] of Object.entries(flowOf)) {
      const craft = readOutput(out, outPath(lang, `/${slug}`)).match(/<section aria-labelledby="craft-h">([\s\S]*?)<\/section>/)?.[1]
      assert.ok(craft && craft.includes(`id="path-${flow}"`))
      const tiles = [...craft.matchAll(/<li><a href="([^"]+)"><span class="task-name">/g)].map((m) => m[1])
      const tasks = new Set(articles.filter((a) => a.owner === slug && a.langs.includes(lang)).map((a) => a.topic))
      assert.deepEqual(new Set(tiles), new Set([...tasks].map((t) => routeIn(lang, `/guides/${t}`))))
      assert.ok((craft.match(/<a href=/g) ?? []).length < 20)
    }

    // TOC disclosure
    for (const item of [guides[0], articles.find((a) => a.langs.includes('en'))]) {
      const nav = readOutput(out, outPath(lang, routeOf(item))).match(/<nav class="guide-contents" aria-label="[^"]+">([\s\S]*?)<\/nav>/)?.[1]
      assert.ok(nav && /^<details><summary>/.test(nav) && !/<details open/.test(nav))
      assert.match(nav, /matchMedia\('\(min-width: 961px\)'\)\.matches\)document\.currentScript\.previousElementSibling\.open=true/)
      assert.ok((nav.match(/<a href="#/g) ?? []).length >= 3)
    }

    // Skill groups on large task pages
    const aiPages = [1, 2, 3].map((n) => join(out, outPath(lang, `/guides/ai-video${n > 1 ? `/page/${n}` : ''}`), 'index.html')).filter(existsSync).map((f) => readFileSync(f, 'utf8'))
    const heads = aiPages.flatMap((html) => [...html.matchAll(/<h3 class="skill-group"><span class="skill-group-name">([^<]+)<\/span>(?:<a class="skill-chip" href="([^"]+)"><code>([a-z0-9-]+)<\/code><\/a>)?/g)].map((m) => ({ label: m[1], url: m[2], name: m[3] })))
    assert.deepEqual([...new Set(heads.filter((h) => h.name).map((h) => h.name))].slice(0, 3), ['short-drama-video-prompts', 'short-drama-storyboard', 'short-drama-edit'])
    for (const h of heads.filter((x) => x.name)) {
      assert.equal(h.label, labels[h.name][lang])
      assert.match(h.url, new RegExp(`/blob/[a-f0-9]{40}/skills/${h.name}/SKILL\\.md$`))
    }
    assert.doesNotMatch(aiPages[0].match(/<section aria-labelledby="topic-more">([\s\S]*?)<\/section>/)[1], /<\/a><p>(?!<)/)
  }

  for (const item of reading) {
    for (const lang of item.langs ?? LANGS) {
      const strip = readOutput(out, outPath(lang, routeOf(item))).match(/<p class="method-strip">[\s\S]*?<\/p>/)?.[0]
      assert.ok(strip)
      assert.match(strip, /class="skill-chip" href="https:\/\/github\.com\/zenstory-ai\/[^/]+\/blob\/[a-f0-9]{40}\/(?:packages\/knowledge\/[^/]+\/)?skills\/[a-z0-9-]+\/SKILL\.md"/)
    }
  }
  for (const name of new Set(reading.map((i) => i.skill?.name).filter(Boolean))) assert.ok(labels[name]?.en && labels[name]?.zh)
})

test('guide search ranks title matches first, understands question phrasing and synonyms, and finds glossary terms', async (t) => {
  const { Window } = await import('happy-dom')
  const html = readOutput(out, 'zh/guides')
  const window = new Window({ url: 'https://zenstory.ai/zh/guides' })
  t.after(() => window.close())
  const parsed = new window.DOMParser().parseFromString(html, 'text/html')
  const scripts = [...parsed.querySelectorAll('script')]
  const script = scripts.map((node) => node.textContent ?? '').find((src) => src.includes('data-guide-search'))
  assert.ok(script)
  for (const node of scripts) node.remove()
  window.document.body.replaceChildren(...parsed.body.childNodes)
  window.eval(script)
  const input = window.document.getElementById('guide-query')
  const search = (query) => {
    input.value = query
    input.dispatchEvent(new window.Event('input'))
    return [...window.document.querySelectorAll('[data-search-results] li')].filter((li) => !li.hidden).map((li) => li.querySelector('a').getAttribute('href'))
  }
  assert.equal(search('去AI味')[0], '/zh/oh-story/revise-ai-prose')
  assert.equal(search('对白')[0], '/zh/oh-story/character-dialogue')
  assert.equal(search('怎么写开头')[0], '/zh/oh-story/novel-opening')
  assert.equal(search('拆文')[0], '/zh/oh-story/learn-from-fiction')
  assert.equal(search('游戏存档怎么做')[0], '/zh/novel-to-game/design-story-game-saves')
  const scan = search('扫榜')
  assert.equal(scan[0], '/zh/oh-story/scan-web-fiction-charts')
  assert.ok(scan.includes('/zh/glossary/saobang'))
  search('')
  assert.ok([...window.document.querySelectorAll('[data-library-browse]')].every((node) => !node.hidden))
})
