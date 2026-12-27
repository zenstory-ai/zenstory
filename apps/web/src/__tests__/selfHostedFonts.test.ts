import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { readComposedStylesheet } from '../test/readStylesheet';

const GOOGLE_FONTS_HOST_RE = /fonts\.googleapis\.com|fonts\.gstatic\.com/i;

function extractFontFaceBlocks(css: string): string[] {
  return [...css.matchAll(/@font-face\s*\{[\s\S]*?\}/g)].map((m) => m[0]);
}

function extractLocalFontUrls(css: string): string[] {
  return [...css.matchAll(/url\(["']?(\/fonts\/[^)"']+\.woff2(?:\?v=[0-9a-f]{10})?)["']?\)/g)].map((m) => m[1]);
}

describe('self-hosted fonts contract', () => {
  it('contains zero Google Fonts references across app HTML and stylesheets', () => {
    const files = [
      'index.html',
      'src/index.css',
    ];

    for (const file of files) {
      const content = file.endsWith('.css') ? readComposedStylesheet(file) : readFileSync(file, 'utf8');
      expect(content, `${file} must not reference Google Fonts`).not.toMatch(GOOGLE_FONTS_HOST_RE);
    }
  });

  it('ships a valid WOFF2 file on disk with matching content-hash ?v= and font-display: swap for every local /fonts/*.woff2 URL in CSS', () => {
    const stylesheets = ['src/index.css'];
    const allFontUrls = new Set<string>();

    for (const stylesheet of stylesheets) {
      const css = readComposedStylesheet(stylesheet);
      const blocks = extractFontFaceBlocks(css);
      expect(blocks.length, `${stylesheet} should declare @font-face rules`).toBeGreaterThan(0);

      for (const block of blocks) {
        expect(block, `${stylesheet} @font-face must set font-display: swap`).toMatch(
          /font-display:\s*swap\s*;/,
        );
        const urls = extractLocalFontUrls(block);
        expect(urls.length, `${stylesheet} @font-face must reference a local /fonts/*.woff2`).toBeGreaterThan(0);
        for (const url of urls) {
          allFontUrls.add(url);
        }
      }
    }

    expect(allFontUrls.size).toBeGreaterThanOrEqual(4);

    for (const url of allFontUrls) {
      const [pathname, query] = url.split('?');
      const diskPath = join('public', pathname.replace(/^\//, ''));
      expect(existsSync(diskPath), `Missing self-hosted font file: ${diskPath}`).toBe(true);
      const bytes = readFileSync(diskPath);
      expect(bytes.length, `Empty font file: ${diskPath}`).toBeGreaterThan(1024);
      expect(bytes.subarray(0, 4).toString('ascii'), `${diskPath} must be a valid WOFF2 binary`).toBe('wOF2');
      const expectedHash = createHash('sha256').update(bytes).digest('hex').slice(0, 10);
      expect(query, `${url} must carry ?v=<sha256-10> so Vercel can serve it immutable`).toBe(`v=${expectedHash}`);
    }
  });

  it('keeps expected primary Latin/Mono families and native CJK system fallbacks in workbench CSS tokens', () => {
    const css = readComposedStylesheet('src/index.css');

    expect(css).toMatch(/--font-display:\s*"Crimson Pro"[^;]*Songti SC[^;]*serif;/);
    expect(css).toMatch(/--font-body:\s*"Source Serif 4"[^;]*Songti SC[^;]*serif;/);
    expect(css).toMatch(/--font-sans:\s*"Plus Jakarta Sans"[^;]*PingFang SC[^;]*sans-serif;/);
    expect(css).toMatch(/--font-mono:\s*"JetBrains Mono"[^;]*monospace;/);
    expect(css).toMatch(/:root:lang\(vi\)\s*\{[^}]*--font-sans:[^}]*-apple-system[^}]*sans-serif;/);
  });
});
