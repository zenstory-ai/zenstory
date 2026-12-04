/** Shared helpers for the site generator tests (not a test file itself). */
import assert from 'node:assert/strict'
import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
export const scriptsDir = resolve(here, '..')
export const webRoot = resolve(scriptsDir, '..')
export const GENERATOR_FILES = ['build-org-pages.mjs', 'site-shell.mjs', 'org-pages.css']
export const LANGS = ['en', 'zh']
export const LOCALE = { en: 'en', zh: 'zh-CN' }
export const OG_LOCALE = { en: 'en_US', zh: 'zh_CN' }

export const routeIn = (lang, route) => (lang === 'zh' ? (route === '/' ? '/zh' : `/zh${route}`) : route)
export const outPath = (lang, route) => (lang === 'en' && route === '/' ? 'org-home' : routeIn(lang, route).slice(1))
export const urlIn = (lang, route) => `https://zenstory.ai${routeIn(lang, route)}`
export const otherLang = (lang) => (lang === 'zh' ? 'en' : 'zh')

export const loadContent = (name) => JSON.parse(readFileSync(join(webRoot, 'content', `${name}.json`), 'utf8'))
export const readOutput = (outDir, route) => readFileSync(join(outDir, route, 'index.html'), 'utf8')
export const matches = (html, pattern) => [...html.matchAll(pattern)]
export const escapeHtml = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
export const richText = (s) => escapeHtml(s).replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\[([^\]]+)\]\((https?:\/\/[^)]+)\)/g, '<a href="$2">$1</a>')
export const graphOf = (html) => JSON.parse(matches(html, /<script type="application\/ld\+json">([\s\S]*?)<\/script>/gi)[0][1])['@graph']

/** Chinese pages point organization links written as absolute zenstory.ai URLs at the /zh site (single-URL pages stay). */
export const zhLinks = (html) => html.replace(/href="https:\/\/zenstory\.ai(\/(?!zh(?:[/?#"])|docs(?:[/?#"])|privacy-policy(?:[/?#"])|terms-of-service(?:[/?#"])|llms\.txt(?:[?#"]))[^"]*)"/g, (m, path) => `href="${path === '/' ? '/zh' : `/zh${path}`}"`)
export const richIn = (lang, s) => (lang === 'zh' ? zhLinks(richText(s)) : richText(s))

export const runScript = (script, outDir, cwd = webRoot, { allowFail = false } = {}) => {
  const result = spawnSync(process.execPath, [join(cwd, 'scripts', script), outDir], { cwd, encoding: 'utf8' })
  if (!allowFail) assert.equal(result.status, 0, `${script} failed:\n${result.stdout}\n${result.stderr}`)
  return result
}

export const assertPinnedGitHubSource = (url, ownerGithub, expectedSha) => {
  const parsed = new URL(url)
  assert.equal(parsed.origin, 'https://github.com')
  assert.match(parsed.pathname, expectedSha ? new RegExp(`/blob/${expectedSha}/`) : /^\/zenstory-ai\/[^/]+\/blob\/[a-f0-9]{40}\/.+/)
  assert.equal(parsed.pathname.split('/').slice(0, 3).join('/'), new URL(ownerGithub).pathname)
  assert.match(parsed.hash, /^#L\d+(?:-L\d+)?$/)
}

export const createOrgSandbox = (t, prefix, { articles } = {}) => {
  const root = mkdtempSync(join(tmpdir(), prefix))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  mkdirSync(join(root, 'scripts'))
  cpSync(join(webRoot, 'content'), join(root, 'content'), { recursive: true })
  for (const file of GENERATOR_FILES) cpSync(join(scriptsDir, file), join(root, 'scripts', file))
  if (articles !== undefined) {
    writeFileSync(join(root, 'content/articles.json'), JSON.stringify(articles))
    writeFileSync(join(root, 'content/home-reading.json'), JSON.stringify({ ...JSON.parse(readFileSync(join(root, 'content/home-reading.json'), 'utf8')), levels: [] }))
  }
  return root
}

export const mutateJsonFile = (file, mutate) => {
  const data = JSON.parse(readFileSync(file, 'utf8'))
  mutate(data)
  writeFileSync(file, `${JSON.stringify(data, null, 2)}\n`)
}
