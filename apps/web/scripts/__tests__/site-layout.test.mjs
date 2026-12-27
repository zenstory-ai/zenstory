import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, mkdtempSync, writeFileSync, existsSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { finalizeSite, vercelConfig } from '../build-site-layout.mjs'

test('root favicon is a real multi-size icon for clients that ignore the SVG link', () => {
  const icon = readFileSync(new URL('../../public/favicon.ico', import.meta.url))
  assert.equal(icon.readUInt16LE(0), 0, 'ICO reserved field')
  assert.equal(icon.readUInt16LE(2), 1, 'ICO image type')
  const count = icon.readUInt16LE(4)
  assert.ok(count >= 3, 'ICO contains at least 16, 32 and 48 px images')
  const sizes = new Set(
    Array.from({ length: count }, (_, index) => {
      const width = icon[6 + index * 16]
      const height = icon[7 + index * 16]
      assert.equal(width, height, 'favicon frames are square')
      return width || 256
    }),
  )
  assert.deepEqual([...sizes].sort((a, b) => a - b).slice(0, 3), [16, 32, 48])
})

test('production API fallback carries ordinary API paths but never paths charged per client network', () => {
  const matcher = (rule) => new RegExp(`^/${rule.source.slice('/:path('.length, -1)}$`, 'i')
  const fallback = vercelConfig.rewrites.find((rule) => rule.destination === 'https://api.zenstory.ai/:path')
  const matches = matcher(fallback)

  for (const path of [
    '/api',
    '/api/health',
    '/api/auth/google',
    '/api/auth/google/callback',
    '/api/v1/projects',
    '/api/v1/agent/suggest',
    '/api/v1/agent/steer',
    '/api/v1/agent/stop',
    '/api/v1/agent/streams',
    '/api/v1/editor/other',
  ]) {
    assert.equal(matches.test(path), true, path)
  }
  for (const path of [
    '/api/v1/agent/stream',
    '/api/v1/agent/stream/',
    '/api/v1/materials/upload',
    '/api/v1/materials/upload/',
    '/API/V1/AGENT/STREAM',
  ]) {
    assert.equal(matches.test(path), false, path)
  }

  // Nothing else on a production host may pick those paths up and send them to the API or the SPA.
  const previewOnly = (rule) => rule.has?.some((item) => item.value.startsWith('app-preview'))
  for (const rule of vercelConfig.rewrites.filter((item) => !previewOnly(item))) {
    if (!rule.source.startsWith('/:path(')) continue
    for (const path of ['/api/v1/agent/stream', '/api/v1/materials/upload']) {
      assert.equal(matcher(rule).test(path), false, `${rule.source} -> ${path}`)
    }
  }

  // Preview builds use the same origin, so their proxy stays whole.
  const preview = vercelConfig.rewrites.find((rule) => rule.destination.includes('staging-api'))
  assert.equal(matcher(preview).test('/api/v1/agent/stream'), true)
})

test('Vercel config is source-controlled, app-only, and API bypasses the SPA', () => {
  assert.deepEqual(JSON.parse(readFileSync(new URL('../../vercel.json', import.meta.url))), vercelConfig)
  assert.equal(vercelConfig.rewrites[0].source, '/:path(api(?:/.*)?)')
  assert.equal(vercelConfig.rewrites[0].destination, 'https://staging-api-staging-a289.up.railway.app/:path')
  assert.deepEqual(vercelConfig.rewrites[0].has, [
    {
      type: 'host',
      value: 'app-preview\\.zenstory\\.ai|.*\\.vercel\\.app',
    },
  ])
  assert.equal(vercelConfig.rewrites[1].destination, 'https://api.zenstory.ai/:path')
  assert.equal(vercelConfig.rewrites[1].has, undefined)
  assert.ok(
    vercelConfig.headers.some(
      (r) =>
        r.source === '/:path(api(?:/.*)?)' &&
        r.headers.some((h) => h.key === 'x-vercel-enable-rewrite-caching' && h.value === '0'),
    ),
  )
  const scripts = JSON.parse(readFileSync(new URL('../../package.json', import.meta.url))).scripts
  assert.equal(vercelConfig.buildCommand, 'npm run build:vercel')
  assert.equal(vercelConfig.installCommand, 'npm install --legacy-peer-deps')
  assert.equal(readFileSync(new URL('../../.npmrc', import.meta.url), 'utf8'), 'legacy-peer-deps=true\n')
  assert.ok(!scripts.build.includes('build-site-layout'), 'Default/Docker build retains a normal root app index')
  assert.match(scripts['build:vercel'], /build-site-layout/)
  const workflow = readFileSync(new URL('../../../../.github/workflows/ci.yml', import.meta.url), 'utf8')
  for (const [, script] of workflow.matchAll(/npm run ([\w:-]+)/g)) assert.ok(scripts[script], `CI script ${script} exists`)
  assert.ok(!vercelConfig.routes)
  assert.ok(vercelConfig.headers.some((r) => r.source === '/:path(.*)' && r.has), 'Preview headers must include root slash')
  assert.ok(vercelConfig.rewrites.at(-1).has, 'SPA fallback must be host-scoped')
})

test('missing Vite assets bypass the SPA fallback while app deep links still match', () => {
  const fallback = vercelConfig.rewrites.at(-1)
  assert.equal(fallback.destination, '/_app/index.html')
  const matchesPath = (path) => new RegExp(`^(?:${fallback.source.slice(7, -1)})$`).test(path.slice(1))
  const matchesHost = (host) =>
    fallback.has.some((rule) => rule.type === 'host' && new RegExp(`^(?:${rule.value})$`).test(host))

  for (const host of ['app.zenstory.ai', 'app-preview.zenstory.ai', 'stale-assets.vercel.app']) {
    assert.ok(matchesHost(host), `${host} keeps the existing app fallback`)
    for (const path of [
      '/assets',
      '/assets/',
      '/assets/AdminRoute-CESi9LW4.js',
      '/assets/nested/missing.js',
      '/fonts',
      '/fonts/',
      '/fonts/missing.woff2',
    ]) {
      assert.equal(matchesPath(path), false, `${host}${path} must reach a real filesystem 404`)
    }
    for (const path of ['/admin/payment-orders', '/project/synthetic', '/docs/user-guide/editor', '/assets-archive']) {
      assert.ok(matchesPath(path), `${host}${path} remains an app deep link`)
    }
  }
  for (const host of ['zenstory.ai', 'geo-preview.zenstory.ai']) assert.equal(matchesHost(host), false)
})

test('only content-addressed URLs get a year-long immutable cache', () => {
  const cacheControl = (path, query = {}) =>
    vercelConfig.headers
      .filter((rule) => new RegExp(`^${rule.source.replace(/:\w+\(/g, '(')}$`).test(path))
      .filter((rule) => (rule.has ?? []).every((condition) => condition.type !== 'query' || condition.key in query))
      .flatMap((rule) =>
        rule.headers
          .filter((header) => header.key.toLowerCase() === 'cache-control')
          .map((header) => header.value),
      )
      .join(', ')

  for (const path of ['/assets/index-DHri9pxn.js', '/assets/index-BIH8wqnx.css']) {
    assert.match(cacheControl(path), /immutable/, path)
  }
  assert.match(cacheControl('/locales/zh/common.json', { v: 'abc123' }), /immutable/)
  assert.match(cacheControl('/fonts/plus-jakarta-sans-latin.woff2', { v: 'cd8db90cd9' }), /max-age=31536000, immutable/)
  assert.match(cacheControl('/brand/zenstory-ai-mark.svg', { v: 'abc123' }), /max-age=31536000, immutable/)
  assert.match(cacheControl('/favicon.ico'), /max-age=604800/)
  assert.doesNotMatch(cacheControl('/favicon.ico'), /immutable/)
  assert.match(cacheControl('/favicon.svg'), /max-age=604800/)
  assert.doesNotMatch(cacheControl('/favicon.svg'), /immutable/)
  assert.match(cacheControl('/fonts/plus-jakarta-sans-latin.woff2'), /max-age=604800/)
  assert.doesNotMatch(cacheControl('/fonts/plus-jakarta-sans-latin.woff2'), /immutable/)
  for (const path of [
    '/',
    '/index.html',
    '/_app/index.html',
    '/_app/home.html',
    '/assets-archive',
    '/version.json',
    '/locales/zh/common.json',
    '/brand/zenstory-ai-mark.svg',
    '/favicon.svg',
    '/sitemap.xml',
    '/robots.txt',
  ]) {
    assert.doesNotMatch(cacheControl(path), /immutable/, `${path} can change in place and must stay revalidatable`)
  }
})

test('post-build output cannot shadow host rewrites; app sitemap stays focused on / and /pricing', () => {
  const dir = mkdtempSync(join(tmpdir(), 'app-layout-'))
  try {
    writeFileSync(
      join(dir, 'index.html'),
      '<html><head><title>App</title><meta name="description" content="App" /></head><body><div id="root"></div></body></html>',
    )
    writeFileSync(join(dir, 'robots.txt'), 'old robots')
    writeFileSync(join(dir, 'sitemap.xml'), 'old sitemap')
    writeFileSync(join(dir, 'favicon.ico'), 'icon bytes')
    finalizeSite(dir)
    for (const f of ['index.html', 'robots.txt', 'sitemap.xml']) assert.equal(existsSync(join(dir, f)), false)
    const appHome = readFileSync(join(dir, '_app/home.html'), 'utf8')
    const appPricing = readFileSync(join(dir, '_app/pricing.html'), 'utf8')
    assert.match(appHome, /href="https:\/\/app\.zenstory\.ai\/"/)
    assert.match(appPricing, /href="https:\/\/app\.zenstory\.ai\/pricing"/)
    for (const html of [appHome, appPricing]) {
      assert.match(html, /<div id="root"><main><h1>[^<]+<\/h1><p>[^<]+<\/p>/)
      assert.equal((html.match(/<h1\b/g) ?? []).length, 1)
    }
    assert.doesNotMatch(readFileSync(join(dir, '_app/index.html'), 'utf8'), /rel="canonical"|<main>/)
    const appMap = readFileSync(join(dir, '_app/sitemap.xml'), 'utf8')
    assert.match(appMap, /https:\/\/app\.zenstory\.ai\/pricing/)
    assert.doesNotMatch(appMap, /\/docs|\/dashboard|\/login/)
    assert.match(readFileSync(join(dir, '_app/robots.txt'), 'utf8'), /Sitemap: https:\/\/app\.zenstory\.ai\/sitemap.xml/)
    assert.equal(readFileSync(join(dir, 'favicon.ico'), 'utf8'), 'icon bytes')
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('all protected/public route roots are classified and site prefixes redirect to zenstory.ai', () => {
  const contract = JSON.parse(readFileSync(new URL('../../content/site-routing.json', import.meta.url)))
  for (const prefix of ['zh', 'en', 'research']) {
    assert.ok(contract.sitePrefixes.includes(prefix), `${prefix} belongs on the organization host`)
  }
  for (const prefix of ['docs', 'privacy-policy', 'terms-of-service']) {
    assert.ok(contract.sharedPrefixes.includes(prefix))
    assert.equal(contract.sitePrefixes.includes(prefix), false)
  }
  const siteRedirect = vercelConfig.redirects.find(
    (r) => r.source.includes('(?:zh|') && !r.source.endsWith('/index.html') && r.destination === 'https://zenstory.ai/:path' && r.has,
  )
  assert.ok(siteRedirect, 'app host must send /zh/*, /en/*, /research/* and org routes to zenstory.ai')
  const redirectRe = new RegExp(`^/${siteRedirect.source.slice('/:path('.length, -1)}$`)
  for (const path of ['/research', '/research/deslop-empirical-benchmark', '/en/docs', '/en/docs/advanced/ai-memory', '/zh', '/zh/guides']) {
    assert.equal(redirectRe.test(path), true, `expected redirect to zenstory.ai: ${path}`)
  }
  for (const path of ['/', '/pricing', '/docs', '/docs/getting-started/quick-start', '/privacy-policy', '/terms-of-service', '/login']) {
    assert.equal(redirectRe.test(path), false, `must stay on app.zenstory.ai: ${path}`)
  }
  const src = readFileSync(new URL('../../src/App.tsx', import.meta.url), 'utf8')
  for (const [, path] of src.matchAll(/path="(\/[^"*]+)"/g)) {
    assert.ok([...contract.sitePrefixes, ...contract.appPrefixes, ...contract.sharedPrefixes].includes(path.split('/')[1]), path)
  }
  for (const path of ['/_app/index.html', '/_app/home.html', '/_app/robots.txt', '/_app/sitemap.xml']) {
    assert.ok(vercelConfig.redirects.some((r) => r.source === path), `missing canonical alias ${path}`)
  }
})

test('X-Robots-Tag noindex prevents Soft-404 and duplicate SPA indexing while keeping /, /pricing, API and assets untouched', () => {
  const noindexRule = vercelConfig.headers.find(
    (r) => !r.has && r.headers.some((h) => h.key === 'X-Robots-Tag' && h.value === 'noindex, nofollow'),
  )
  assert.ok(noindexRule, 'missing app-host X-Robots-Tag noindex, nofollow header rule')
  const matchesNoindex = new RegExp(`^/${noindexRule.source.slice('/:path('.length, -1)}$`)

  // Must receive X-Robots-Tag: noindex, nofollow (embedded shared SPA routes, auth/app routes, and unknown 404 paths)
  for (const path of [
    '/login',
    '/register',
    '/dashboard',
    '/project/abc',
    '/materials/123',
    '/admin',
    '/docs',
    '/docs/getting-started/quick-start',
    '/privacy-policy',
    '/terms-of-service',
    '/pricing/nonexistent-404',
    '/assets-archive',
    '/nonexistent-404',
  ]) {
    assert.equal(matchesNoindex.test(path), true, `expected X-Robots-Tag noindex on ${path}`)
  }

  // Must NOT receive X-Robots-Tag: noindex (public indexable pages, 308 redirect routes, API proxy, static assets, crawler files, internal _app targets)
  for (const path of [
    '/',
    '/pricing',
    '/pricing/',
    '/index.html',
    '/research',
    '/research/deslop-empirical-benchmark',
    '/en/docs',
    '/en/docs/advanced/ai-memory',
    '/zh/guides',
    '/drama-skills',
    '/oh-story/revise-ai-prose',
    '/api',
    '/api/v1/health',
    '/api/v1/agent/stream',
    '/assets/index.js',
    '/fonts/plus-jakarta-sans-latin.woff2',
    '/brand/zenstory-ai-mark.svg',
    '/locales/zh/common.json',
    '/robots.txt',
    '/sitemap.xml',
    '/favicon.ico',
    '/favicon.svg',
    '/version.json',
    '/1e4acbc11fe3407a8a641d69a13af696.txt',
    '/_app/home.html',
    '/_app/pricing.html',
  ]) {
    assert.equal(matchesNoindex.test(path), false, `must NOT emit X-Robots-Tag noindex on ${path}`)
  }
})

test('domain finalizer rejects contaminated shell metadata before generating files', () => {
  const dir = mkdtempSync(join(tmpdir(), 'app-layout-reject-'))
  try {
    for (const tag of [
      '<link rel="canonical" href="https://stale.example/">',
      '<meta property="og:url" content="https://stale.example/">',
      '<script type="application/ld+json">{}</script>',
    ]) {
      writeFileSync(join(dir, 'index.html'), `<html><head>${tag}</head><body><div id="root"></div></body></html>`)
      assert.throws(() => finalizeSite(dir), /metadata-free/i)
      assert.equal(existsSync(join(dir, '_app')), false)
    }
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})
