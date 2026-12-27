#!/usr/bin/env node
/** App-host Vercel layout and routing contract for app.zenstory.ai.
 * The zenstory.ai organization site is built and hosted independently
 * (worldwonderer/zenstory-site -> Vercel project zenstory-site).
 *
 * Vercel checks filesystem files before rewrites: relocate root index.html,
 * robots.txt and sitemap.xml into _app/ so host rules remain deterministic.
 * Keep vercel.json checked in and regenerate it with --write-config; build
 * refuses configuration drift.
 */
import { readFileSync, writeFileSync, mkdirSync, renameSync, rmSync, existsSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import assert from 'node:assert/strict'

const web = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const contract = JSON.parse(readFileSync(join(web, 'content/site-routing.json'), 'utf8'))
const {
  siteOrigin: SITE,
  appOrigin: APP,
  apiOrigin: API,
  previewApiOrigin: PREVIEW_API,
  previewSiteOrigin: PREVIEW_SITE,
  previewAppOrigin: PREVIEW_APP,
} = contract
const escapeRegex = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
const host = (value) => [{ type: 'host', value }]
const hosts = (origins) => origins.map((s) => escapeRegex(new URL(s).hostname)).join('|')
const appHosts = hosts([APP, PREVIEW_APP])
const previews = `${hosts([PREVIEW_APP])}|.*\\.vercel\\.app`
const prefixPattern = (prefixes) => `/:path((?:${prefixes.map(escapeRegex).join('|')})(?:/.*)?)`
const sitePaths = prefixPattern(contract.sitePrefixes)
const sharedPaths = prefixPattern(contract.sharedPrefixes)
// Everything on app.zenstory.ai except the 2 public indexable pages (/, /pricing), 308 redirect
// routes (sitePrefixes and /index.html, which transfer signal cleanly to canonical URLs without
// carrying noindex on the redirect response), API proxy, internal rewrite targets, and
// static/crawler assets receives `X-Robots-Tag: noindex, nofollow`.
// This prevents embedded SPA routes (/docs, /privacy-policy, /terms-of-service) and unknown SPA
// fallback paths from creating duplicate or Soft-404 entries in Search Console without changing
// any app runtime behavior.
const sitePrefixLookahead = contract.sitePrefixes.map((p) => `${escapeRegex(p)}(?:/|$)`).join('|')
const appNoindexPaths = `/:path((?!pricing(?:/$|$)|index\\.html$|${sitePrefixLookahead}|api(?:/|$)|assets(?:/|$)|fonts(?:/|$)|brand(?:/|$)|locales(?:/|$)|_app(?:/|$)|robots\\.txt$|sitemap\\.xml$|favicon\\.(?:ico|svg)$|version\\.json$|1e4acbc11fe3407a8a641d69a13af696\\.txt$).+)`
const redirect = (source, destination, has) => ({
  source,
  destination,
  permanent: true,
  ...(has ? { has } : {}),
})
// The production fallback reaches the API from Vercel's rotating egress addresses, so it cannot carry
// requests charged per client network. Production clients call the API origin directly.
const apiFallbackSource = `/:path(api(?!/(?:${contract.apiFallbackExcludedPaths.join('|')})(?:/|$))(?:/.*)?)`
const rewrite = (source, destination, value) => ({
  source,
  destination,
  ...(value ? { has: host(value) } : {}),
})
const internalAliases = {
  '/_app': `${APP}/`,
  '/_app/': `${APP}/`,
  '/_app/index.html': `${APP}/`,
  '/_app/home.html': `${APP}/`,
  '/_app/pricing.html': `${APP}/pricing`,
  '/_app/robots.txt': `${APP}/robots.txt`,
  '/_app/sitemap.xml': `${APP}/sitemap.xml`,
}
export const vercelConfig = {
  $schema: 'https://openapi.vercel.sh/vercel.json',
  buildCommand: 'npm run build:vercel',
  outputDirectory: 'dist',
  installCommand: 'npm install --legacy-peer-deps',
  devCommand: 'npm run dev',
  framework: 'vite',
  redirects: [
    ...Object.entries(internalAliases).map(([source, destination]) => redirect(source, destination)),
    // Explicit document aliases must not leave duplicate HTML URLs indexed.
    redirect('/index.html', `${APP}/`, host(appHosts)),
    redirect(`${sharedPaths}/index.html`, `${APP}/:path`, host('app\\.zenstory\\.ai')),
    redirect(`${sharedPaths}/index.html`, `${PREVIEW_APP}/:path`, host('app-preview\\.zenstory\\.ai')),
    redirect(`${sitePaths}/index.html`, `${SITE}/:path`, host('app\\.zenstory\\.ai')),
    redirect(`${sitePaths}/index.html`, `${PREVIEW_SITE}/:path`, host('app-preview\\.zenstory\\.ai')),
    redirect(sitePaths, `${SITE}/:path`, host('app\\.zenstory\\.ai')),
    redirect(sitePaths, `${PREVIEW_SITE}/:path`, host('app-preview\\.zenstory\\.ai')),
  ],
  headers: [
    { source: '/:path(.*)', has: host(previews), headers: [{ key: 'X-Robots-Tag', value: 'noindex' }] },
    {
      source: appNoindexPaths,
      headers: [{ key: 'X-Robots-Tag', value: 'noindex, nofollow' }],
    },
    {
      source: '/:path(api(?:/.*)?)',
      headers: [
        { key: 'Cache-Control', value: 'private, no-store' },
        { key: 'x-vercel-enable-rewrite-caching', value: '0' },
      ],
    },
    {
      source: '/1e4acbc11fe3407a8a641d69a13af696.txt',
      headers: [{ key: 'Cache-Control', value: 'private, no-store' }],
    },
    // Browsers otherwise revalidate every file on every load, and each revalidation is a billed CDN request.
    // Vite names /assets files by content hash and the app requests translations with a build hash (?v=),
    // so those URLs never change content. Entry HTML keeps Vercel's default revalidation.
    { source: '/assets/(.*)', headers: [{ key: 'Cache-Control', value: 'public, max-age=31536000, immutable' }] },
    {
      source: '/locales/(.*)',
      has: [{ type: 'query', key: 'v' }],
      headers: [{ key: 'Cache-Control', value: 'public, max-age=31536000, immutable' }],
    },
    // Unhashed shared files may change in place: keep finite revalidatable TTLs.
    {
      source: '/brand/(.*)',
      headers: [{ key: 'Cache-Control', value: 'public, max-age=3600, stale-while-revalidate=86400' }],
    },
    {
      source: '/brand/(.*)',
      has: [{ type: 'query', key: 'v' }],
      headers: [{ key: 'Cache-Control', value: 'public, max-age=31536000, immutable' }],
    },
    // Self-hosted font subsets: unversioned URLs revalidate weekly; ?v=<hash> URLs are immutable.
    {
      source: '/fonts/(.*)',
      headers: [{ key: 'Cache-Control', value: 'public, max-age=604800, stale-while-revalidate=86400' }],
    },
    {
      source: '/fonts/(.*)',
      has: [{ type: 'query', key: 'v' }],
      headers: [{ key: 'Cache-Control', value: 'public, max-age=31536000, immutable' }],
    },
    // Compatibility clients probe /favicon.ico or /favicon.svg even when HTML inlines a data-URI icon.
    // Keep both fresh for a week without claiming unversioned URLs are immutable.
    {
      source: '/:path(favicon\\.(?:ico|svg))',
      headers: [{ key: 'Cache-Control', value: 'public, max-age=604800' }],
    },
  ],
  rewrites: [
    rewrite('/:path(api(?:/.*)?)', `${PREVIEW_API}/:path`, previews),
    rewrite(apiFallbackSource, `${API}/:path`),
    rewrite('/', '/_app/home.html', `${appHosts}|.*\\.vercel\\.app`),
    rewrite('/pricing', '/_app/pricing.html', `${appHosts}|.*\\.vercel\\.app`),
    ...['robots.txt', 'sitemap.xml'].map((name) =>
      rewrite(`/${name}`, `/_app/${name}`, `${appHosts}|.*\\.vercel\\.app`),
    ),
    // Missing Vite assets, self-hosted fonts, IndexNow key and reserved prefixes must remain platform 404s.
    rewrite(
      '/:path((?!api(?:/|$)|assets(?:/|$)|fonts(?:/|$)|_app(?:/|$)|1e4acbc11fe3407a8a641d69a13af696\\.txt$).*)',
      '/_app/index.html',
      `${appHosts}|.*\\.vercel\\.app`,
    ),
  ],
}

const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;')
const homeContentZh = JSON.parse(readFileSync(join(web, 'public/locales/zh/home.json'), 'utf8'))
const dashboardContentZh = JSON.parse(readFileSync(join(web, 'public/locales/zh/dashboard.json'), 'utf8'))

function pageHead(shell, route, origin, title, description = title, body = '') {
  return shell
    .replace(/<title>[^<]*<\/title>/, `<title>${esc(title)}</title>`)
    .replace(
      /<meta\b[^>]*name=["']description["'][^>]*>/gi,
      `<meta data-rh="true" name="description" content="${esc(description)}" />`,
    )
    .replace(
      /<meta\b[^>]*property=["']og:title["'][^>]*>/gi,
      `<meta data-rh="true" property="og:title" content="${esc(title)}" />`,
    )
    .replace(
      /<meta\b[^>]*property=["']og:description["'][^>]*>/gi,
      `<meta data-rh="true" property="og:description" content="${esc(description)}" />`,
    )
    .replace(
      '</head>',
      `<link data-rh="true" rel="canonical" href="${origin}${route}" /><meta data-rh="true" property="og:url" content="${origin}${route}" /></head>`,
    )
    .replace('<div id="root"></div>', `<div id="root">${body}</div>`)
}

// Static fallback body matches the Chinese default locale (`<html lang="zh-CN">` + `fallbackLng: 'zh'` for crawlers);
// client-side React hydration replaces `#root` children and switches language on `?lang=en` or user preference.
const appHomeTitle = `${homeContentZh.hero.titlePart1}${homeContentZh.hero.titlePart2}`
const appHomeDescription = homeContentZh.hero.description
const appHomeBody = `<main><h1>${esc(appHomeTitle)}</h1><p>${esc(appHomeDescription)}</p><p>${esc(homeContentZh.whyChoose.subtitle)}。支持${esc(homeContentZh.projectTypes.novel.name)}、${esc(homeContentZh.projectTypes.short.name)}、${esc(homeContentZh.projectTypes.screenplay.name)}；${esc(homeContentZh.pricingTeaser.free.badge)}版提供 ${esc(homeContentZh.pricingTeaser.free.title)}，${esc(homeContentZh.features.cloudSave)}，${esc(homeContentZh.features.versionHistory)}。</p><p><a href="${APP}/register">${esc(homeContentZh.nav.getStarted)}</a> · <a href="${APP}/login">${esc(homeContentZh.nav.login)}</a> · <a href="${APP}/pricing">${esc(homeContentZh.nav.pricing)}</a> · <a href="${SITE}/docs">工作台文档</a></p></main>`
const appPricingTitle = dashboardContentZh.billing.compareTitle
const appPricingDescription = `${dashboardContentZh.billing.catalogSubtitle}${dashboardContentZh.billing.summaryStarter} Pro：${dashboardContentZh.billing.summaryCreator}`
const appPricingBody = `<main><h1>${esc(appPricingTitle)}</h1><p>${esc(appPricingDescription)}</p><p>${esc(dashboardContentZh.billing.dailyQuotaResetHint)}${esc(dashboardContentZh.billing.trustFlexible)}。</p><p><a href="${APP}/register">${esc(dashboardContentZh.billing.ctaFreeStart)}</a> · <a href="${APP}/login">${esc(homeContentZh.nav.login)}</a> · <a href="${APP}/">返回工作台首页</a></p></main>`

const sitemap = (origin, routes) =>
  `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">\n${routes.map((route) => `  <url><loc>${esc(origin + route)}</loc></url>`).join('\n')}\n</urlset>\n`

export function finalizeSite(outDir) {
  const shell = readFileSync(join(outDir, 'index.html'), 'utf8')
  assert.equal(shell.split('</head>').length, 2, 'Expected one deterministic head insertion point')
  assert.doesNotMatch(
    shell.slice(0, shell.indexOf('</head>')),
    /canonical|og:url|application\/ld\+json/i,
    'Expected a metadata-free source shell (no canonical, og:url or JSON-LD)',
  )
  assert.ok(shell.includes('<div id="root"></div>'), 'Expected unfilled Vite app shell; finalizer must run only once')

  mkdirSync(join(outDir, '_app'), { recursive: true })
  writeFileSync(join(outDir, '_app/home.html'), pageHead(shell, '/', APP, 'ZenStory — AI 小说写作工作台', appHomeDescription, appHomeBody))
  writeFileSync(join(outDir, '_app/pricing.html'), pageHead(shell, '/pricing', APP, '定价 - ZenStory', appPricingDescription, appPricingBody))
  writeFileSync(join(outDir, '_app/sitemap.xml'), sitemap(APP, ['/', '/pricing']))
  writeFileSync(
    join(outDir, '_app/robots.txt'),
    `User-agent: *\nAllow: /\nDisallow: /api\n${contract.appPrefixes.filter((p) => p !== 'pricing').map((p) => `Disallow: /${p}`).join('\n')}\n\nSitemap: ${APP}/sitemap.xml\n`,
  )
  renameSync(join(outDir, 'index.html'), join(outDir, '_app/index.html'))
  for (const file of ['robots.txt', 'sitemap.xml']) rmSync(join(outDir, file), { force: true })
  for (const file of ['index.html', 'robots.txt', 'sitemap.xml']) {
    assert.equal(existsSync(join(outDir, file)), false, `Root ${file} shadows host routing`)
  }
  console.log('App layout finalized: 2 app sitemap URLs; no root filesystem shadows.')
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  if (process.argv.includes('--write-config')) {
    writeFileSync(join(web, 'vercel.json'), `${JSON.stringify(vercelConfig, null, 2)}\n`)
  } else {
    assert.deepEqual(
      JSON.parse(readFileSync(join(web, 'vercel.json'), 'utf8')),
      vercelConfig,
      'Regenerate vercel.json with node scripts/build-site-layout.mjs --write-config',
    )
    finalizeSite(resolve(process.argv[2] || join(web, 'dist')))
  }
}
