import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createHash } from 'node:crypto'
import test, { after, before } from 'node:test'
import { createOrgSandbox, loadContent, mutateJsonFile, runScript, webRoot } from './helpers.mjs'

const languages = {
  en: {
    file: 'org-home/index.html', canonical: 'https://zenstory.ai/', guides: '/guides',
    knowledgeLabels: [/get(?:ting)? started|beginner|start here/i, /workflow/i, /technique|template/i, /troubleshoot|reference/i],
  },
  zh: {
    file: 'zh/index.html', canonical: 'https://zenstory.ai/zh', guides: '/zh/guides',
    knowledgeLabels: [/入门/, /工作流/, /技法|模板/, /排错|参考/],
  },
}

const topics = loadContent('guide-topics')
const showcases = loadContent('showcases')
const projects = loadContent('projects')
const publicRoot = join(webRoot, 'public')
const githubAttachment = /^https:\/\/github\.com\/user-attachments\/assets\/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i

let out
let pages

before(() => {
  out = mkdtempSync(join(tmpdir(), 'zenstory-homepage-showcase-'))
  runScript('build-org-pages.mjs', out)
  pages = Object.fromEntries(Object.entries(languages).map(([lang, cfg]) => [lang, readFileSync(join(out, cfg.file), 'utf8')]))
})

after(() => rmSync(out, { recursive: true, force: true }))

const attribute = (tag, name) => {
  const m = tag.match(new RegExp(`\\b${name}=(?:"([^"]*)"|'([^']*)')`, 'i'))
  return m?.[1] ?? m?.[2]
}
const textOf = (html) => html
  .replace(/<[^>]+>/g, ' ').replace(/&(?:nbsp|#160);/gi, ' ').replace(/&(?:amp|#38);/gi, '&')
  .replace(/&(?:lt|#60);/gi, '<').replace(/&(?:gt|#62);/gi, '>').replace(/&(?:quot|#34);/gi, '"')
  .replace(/&#39;|&apos;/gi, "'").replace(/\s+/g, ' ').trim()

const section = (html, id) => {
  const opening = new RegExp(`<section\\b[^>]*\\baria-labelledby=(?:"${id}"|'${id}')[^>]*>`, 'i').exec(html)
  if (!opening) return undefined
  const rem = html.slice(opening.index + opening[0].length)
  const nextBand = rem.search(/<section\b[^>]*\bclass=(?:"[^"]*\bband\b[^"]*"|'[^']*\bband\b[^']*')/i)
  const mainEnd = rem.search(/<\/main>/i)
  const end = nextBand >= 0 ? nextBand : mainEnd >= 0 ? mainEnd : rem.length
  return html.slice(opening.index, opening.index + opening[0].length + end)
}

const elementsWithClass = (html, className, requiredElement) => {
  const found = []
  for (const m of html.matchAll(/<([a-z][\w-]*)\b[^>]*>/gi)) {
    const el = m[1].toLowerCase()
    if (requiredElement && el !== requiredElement) continue
    if (!(attribute(m[0], 'class')?.split(/\s+/) ?? []).includes(className)) continue
    const end = html.indexOf(`</${el}>`, m.index + m[0].length)
    assert.ok(end >= 0, `unclosed ${el}.${className}`)
    found.push(html.slice(m.index, end + el.length + 3))
  }
  return found
}

const anchors = (html) => [...html.matchAll(/<a\b[^>]*\bhref=(?:"[^"]+"|'[^']+')[^>]*>[\s\S]*?<\/a>/gi)]
  .map((m) => ({ tag: m[0], href: attribute(m[0], 'href'), text: textOf(m[0]) }))

const localPathExists = (href) => {
  const path = href.split(/[?#]/, 1)[0].replace(/^\/+|\/+$/g, '')
  return existsSync(path ? join(out, path, 'index.html') : join(out, 'org-home/index.html'))
}

const isSameLanguageMethod = (lang, href) => (lang === 'zh'
  ? /^\/zh\/[^/?#]+\/[^/?#]+\/?$/.test(href) && !/^\/zh\/(?:guides|projects|compare)\//.test(href)
  : /^\/(?!zh\/)[^/?#]+\/[^/?#]+\/?$/.test(href) && !/^\/(?:guides|projects|compare)\//.test(href))

test('homepage emits indexable bilingual static HTML with opt-in root language script and agreed section order', () => {
  const marker = '<script data-home-language>'
  assert.ok(pages.en.includes(marker) && pages.en.indexOf(marker) < pages.en.indexOf('<body'))
  assert.ok(!pages.zh.includes(marker))
  for (const route of ['projects', 'zh/projects', 'guides', 'oh-story']) {
    const html = readFileSync(join(out, route, 'index.html'), 'utf8')
    assert.ok(!html.includes(marker))
    assert.doesNotMatch(html, /href="\/\?lang=en"[^>]*hreflang="en"/)
  }

  const ids = ['examples-h', 'model-h', 'choose-h', 'guides-h']
  for (const [lang, html] of Object.entries(pages)) {
    assert.ok(html.length < 80000)
    assert.equal((html.match(/<h1\b/gi) ?? []).length, 1)
    assert.match(html, /href="\/\?lang=en"[^>]*hreflang="en"/)
    assert.ok(html.includes(`<link rel="canonical" href="${languages[lang].canonical}">`))
    assert.ok(html.includes('<link rel="alternate" hreflang="en" href="https://zenstory.ai/">'))
    assert.ok(html.includes('<link rel="alternate" hreflang="zh-CN" href="https://zenstory.ai/zh">'))
    assert.ok(html.includes('<link rel="alternate" hreflang="x-default" href="https://zenstory.ai/">'))
    assert.doesNotMatch(html, /<meta\b[^>]*\bcontent=(?:"[^"]*noindex|'[^']*noindex)/i)
    assert.doesNotMatch(html, /<script\b[^>]*\bsrc=/i)
    assert.equal(section(html, 'start-h'), undefined)
    assert.equal(elementsWithClass(html, 'stage-evidence', 'details').length, 0)
    assert.equal(elementsWithClass(html, 'home-paths').length, 0)
    const positions = ids.map((id) => html.indexOf(`id="${id}"`))
    positions.forEach((p, i) => assert.ok(p >= 0, `${lang}: missing ${ids[i]}`))
    assert.deepEqual([...positions].sort((a, b) => a - b), positions)
  }
})

test('hero connects original passage to verified game art with primary catalog CTA and clean source links', () => {
  const item = showcases.find((c) => c.chain)
  const { scene } = item.chain
  assert.equal(createHash('sha256').update(readFileSync(join(publicRoot, scene.file))).digest('hex'), scene.asset_sha256)
  assert.equal(scene.asset_sha256, scene.source_sha256)
  if (scene.webp) assert.equal(createHash('sha256').update(readFileSync(join(publicRoot, scene.webp))).digest('hex'), scene.webp_sha256)

  for (const [lang, html] of Object.entries(pages)) {
    const hero = html.slice(html.indexOf('<main'), html.indexOf('<section'))
    const heroLinks = anchors(hero)
    assert.ok(heroLinks.some(({ href }) => href === '#examples-h'))
    assert.deepEqual(heroLinks.filter(({ tag }) => (attribute(tag, 'class')?.split(/\s+/) ?? []).includes('btn')).map(({ href }) => href), ['#choose-h'])
    assert.doesNotMatch(hero, /npx skills add|Antigravity|OpenClaw|Reasonix|MIT/)

    const caption = hero.match(/<figure class="stage">[\s\S]*<figcaption>([\s\S]*?)<\/figcaption>/)[1]
    assert.deepEqual(anchors(caption).map(({ href }) => href), [item.chain.example, item.demo])
    assert.ok(textOf(caption).length <= (lang === 'en' ? 90 : 40))
    assert.ok(hero.includes(`href="${item.chain.source.url}" title="${item.chain.source.note[lang]}"`))
    const art = heroLinks.find(({ href }) => href === scene.source)
    assert.match(art.tag, /class="tile-media"/)
    assert.ok(art.tag.includes(`src="${scene.file}"`))

    const figure = hero.slice(hero.indexOf('<figure class="stage">'), hero.indexOf('</figure>'))
    assert.ok(textOf(figure).includes(item.chain.source.excerpt.split('。')[0]))
    assert.match(figure, /<blockquote\b[^>]*lang="zh-Hant"/)
    assert.match(textOf(figure), lang === 'zh' ? /原画/ : /art/i)
    if (scene.webp) assert.ok(figure.includes(`<picture><source srcset="${scene.webp}" type="image/webp"><img `))
    assert.doesNotMatch(figure, /story-game-battle\.(?:jpg|webp)|wukong\.webp/)

    const images = hero.match(/<img\b[^>]*>/gi) ?? []
    assert.ok(images.some((img) => {
      const src = attribute(img, 'src') ?? ''
      return src && !src.endsWith('/brand/zenstory-ai-mark.svg') && (attribute(img, 'alt') ?? '').trim()
    }))
  }
})

test('showcase renders 4 non-hero cases with semantic figures, conservative CDN videos, fallbacks, and accessible images', () => {
  assert.equal(showcases.length, 5)
  assert.equal(showcases.filter((i) => i.video).length, 4)
  assert.deepEqual(new Set(showcases.map((i) => i.owner)), new Set(['oh-story', 'drama-skills', 'novel-to-game', 'video-recap']))
  const heroSlug = showcases.find((i) => i.chain).slug

  for (const [lang, html] of Object.entries(pages)) {
    const examples = section(html, 'examples-h')
    const hero = html.slice(html.indexOf('<main'), html.indexOf('<section'))
    const cards = elementsWithClass(examples, 'case-card', 'article')
    assert.equal(cards.length, 4)
    assert.ok(!examples.includes(`id="case-${heroSlug}"`))
    const hint = examples.match(/<p class="swipe-hint" aria-hidden="true">([^<]+)</)?.[1] ?? ''
    assert.ok(hint.includes(String(cards.length)))

    for (const card of cards) {
      assert.ok(textOf(card.match(/<h[23]\b[^>]*>[\s\S]*?<\/h[23]>/i)?.[0] ?? '').length >= 3)
      assert.ok(textOf(card.match(/<p\b[^>]*>[\s\S]*?<\/p>/i)?.[0] ?? '').length >= 12)
      const figure = card.match(/<figure\b[^>]*>[\s\S]*?<\/figure>/i)?.[0]
      assert.ok(figure && textOf(figure.match(/<figcaption\b[^>]*>[\s\S]*?<\/figcaption>/i)?.[0] ?? '').length >= 5)
      const links = anchors(card)
      const methods = links.filter(({ href }) => isSameLanguageMethod(lang, href))
      assert.ok(methods.length >= 1 && methods.every(({ href }) => localPathExists(href)))
      assert.ok(links.some(({ href }) => /^https:\/\/github\.com\/zenstory-ai\//.test(href)))
      for (const src of (card.match(/<source\b[^>]*>/gi) ?? []).map((s) => attribute(s, 'src'))) {
        const fallback = links.find(({ href }) => href === src)
        assert.ok(fallback && fallback.text.length >= 3)
      }
    }

    const videos = [...examples.matchAll(/<video\b[^>]*>[\s\S]*?<\/video>/gi)].map((m) => m[0])
    assert.equal(videos.length, 4)
    for (const video of videos) {
      const opening = video.match(/<video\b[^>]*>/i)[0]
      assert.match(opening, /\bcontrols\b/i)
      assert.match(opening, /\bplaysinline\b/i)
      assert.equal(attribute(opening, 'preload'), 'none')
      assert.doesNotMatch(opening, /\bautoplay\b/i)
      const poster = attribute(opening, 'poster') ?? ''
      assert.match(poster, /^\/(?!\/)[^?#]+$/)
      assert.ok(existsSync(join(publicRoot, poster.replace(/^\//, ''))))
      const sources = video.match(/<source\b[^>]*>/gi) ?? []
      assert.ok(sources.length >= 1)
      for (const s of sources) {
        assert.equal(attribute(s, 'type'), 'video/mp4')
        assert.match(attribute(s, 'src') ?? '', githubAttachment)
      }
    }

    for (const img of `${hero}${examples}`.match(/<img\b[^>]*>/gi) ?? []) {
      assert.match(attribute(img, 'width') ?? '', /^\d+$/)
      assert.match(attribute(img, 'height') ?? '', /^\d+$/)
      assert.ok((attribute(img, 'alt') ?? '').trim())
      assert.match(attribute(img, 'loading') ?? '', /^(?:lazy|eager)$/)
    }
  }
})

test('relationships, tool catalog, and knowledge layers keep agreed structure and links', () => {
  assert.equal(topics.length, 10)
  const libraryRoutes = [
    '/oh-story/agent-skills-for-writers', '/oh-story/novel-outline-template', '/oh-story/novel-opening',
    '/oh-story/import-and-continue', '/drama-skills/novel-to-short-drama', '/novel-to-game/quick-start',
    '/video-recap/video-to-narration', '/video-recap/original-audio-and-narration', '/video-recap/capcut-draft',
  ]

  for (const [lang, html] of Object.entries(pages)) {
    const prefix = lang === 'zh' ? '/zh' : ''

    // Relationships diagram: readable SVG, no disclosure, no tool actions
    const model = section(html, 'model-h')
    assert.match(model, /<svg\b/)
    assert.doesNotMatch(model, /<ol\b|<details\b|<summary\b/)
    assert.equal(anchors(model).length, 0)
    assert.match(model, lang === 'zh' ? /一部小说可以改成短剧或游戏/ : /A novel can become a short drama or a game/)
    assert.match(model, lang === 'zh' ? /现成的视频素材/ : /existing footage/)

    // Tool catalog: 4 creative + 2 environments, 6 h3s, real #start-h links, single workbench signup
    const choose = section(html, 'choose-h')
    assert.equal(elementsWithClass(elementsWithClass(choose, 'tool-grid')[0], 'tool-choice', 'article').length, 4)
    assert.equal(elementsWithClass(elementsWithClass(choose, 'environment-grid')[0], 'tool-choice', 'article').length, 2)
    assert.equal((choose.match(/<h3\b/g) ?? []).length, 6)
    assert.equal(elementsWithClass(choose, 'count').length, 0)
    const rows = elementsWithClass(choose, 'tool-choice', 'article')
    for (const row of rows) {
      const slug = attribute(row.match(/<article\b[^>]*>/i)[0], 'id').replace(/^tool-/, '')
      const project = projects.find((p) => p.slug === slug)
      if (!project.install) continue
      assert.ok(anchors(row).some(({ href }) => href === `${prefix}/${slug}#start-h`))
      const landing = readFileSync(join(out, `${prefix}/${slug}`.replace(/^\//, ''), 'index.html'), 'utf8')
      assert.ok(landing.includes('id="start-h"') && landing.includes(project.install.split(' ').slice(0, 4).join(' ')))
    }
    const wbRow = rows.find((r) => r.includes('id="tool-workbench"'))
    assert.equal(anchors(wbRow).filter(({ href }) => href === `https://app.zenstory.ai/register?lang=${lang}&amp;source=org_home_tools`).length, 1)
    assert.equal(anchors(html).filter(({ href }) => href.startsWith('https://app.zenstory.ai/register?')).length, 1)
    assert.ok(anchors(wbRow).some(({ href }) => href === `${prefix}/workbench`))

    // Knowledge layers: 4 closed native disclosures, distinct more-links, full 10-topic guides index
    const levels = elementsWithClass(section(html, 'guides-h'), 'knowledge-level', 'details')
    assert.equal(levels.length, 4)
    assert.equal(elementsWithClass(html, 'topic-card').length, 0)
    const more = levels.map((level, i) => {
      assert.doesNotMatch(level.match(/^<details\b[^>]*>/)[0], /\bopen(?:[\s=>])/)
      assert.match(level, /<summary>[\s\S]*?<h3\b/)
      assert.match(textOf(level), languages[lang].knowledgeLabels[i])
      const links = anchors(level).filter(({ href }) => href.startsWith('/')).map(({ href }) => href.split('#')[0])
      assert.ok(links.length >= 1 && links.every(localPathExists))
      return anchors(level).find(({ tag }) => (attribute(tag, 'class') ?? '').split(/\s+/).includes('topic-more'))
    })
    assert.equal(new Set(more.map(({ text }) => text)).size, 4)
    for (const { href } of more) {
      const [path, fragment] = href.split('#')
      assert.ok(localPathExists(path))
      if (fragment) assert.ok(readFileSync(join(out, path.replace(/^\/+/, ''), 'index.html'), 'utf8').includes(`id="${fragment}"`))
    }
    assert.ok(!more[2].href.endsWith('/guides/ai-video'))
    assert.match(more[3].text, lang === 'en' ? /term|glossary/i : /术语/)

    const index = readFileSync(join(out, languages[lang].guides.replace(/^\//, ''), 'index.html'), 'utf8')
    for (const topic of topics) assert.ok(index.includes(`href="${languages[lang].guides}/${topic.slug}"`))
    for (const route of libraryRoutes) {
      const href = `${prefix}${route}`
      assert.ok(localPathExists(href) && anchors(index).some((l) => l.href === href))
    }
  }
})

test('generator fails before publishing on invalid showcase method, missing tool role, or unknown knowledge article', (t) => {
  const cases = [
    ['showcases.json', (items) => { items[0].method = '/novel-to-game/nonexistent' }],
    ['home-reading.json', (reading) => { delete reading.tools['oh-story'] }],
    ['home-reading.json', (reading) => { reading.levels[0][4][0] = 'nonexistent-home-reading-slug' }],
  ]
  for (const [file, mutate] of cases) {
    const root = createOrgSandbox(t, 'zenstory-homepage-invalid-')
    mutateJsonFile(join(root, 'content', file), mutate)
    const outDir = join(root, 'output')
    const result = runScript('build-org-pages.mjs', outDir, root, { allowFail: true })
    assert.notEqual(result.status, 0, `${file} invalid fixture should fail`)
    assert.ok(!existsSync(join(outDir, 'org-home/index.html')))
  }
})
