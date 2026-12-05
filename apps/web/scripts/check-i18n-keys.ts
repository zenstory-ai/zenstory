import { readFileSync, readdirSync, existsSync } from 'fs';
import { join, dirname } from 'path';
import { fileURLToPath } from 'url';
import { LOCALE_LANGUAGES } from '../src/lib/localeNamespaces';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);

const LOCALES_DIR = join(__dirname, '../public/locales');
const BASE_LOCALE = 'en';
const PLURAL_SUFFIX_RE = /_(?:zero|one|two|few|many|other)$/;
const PLACEHOLDER_RE = /\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}/g;

const GREEN = '\x1b[32m';
const RED = '\x1b[31m';
const YELLOW = '\x1b[33m';
const GRAY = '\x1b[90m';
const BOLD = '\x1b[1m';
const RESET = '\x1b[0m';

function getLeafMap(obj: Record<string, unknown>, prefix = ''): Map<string, string> {
  const map = new Map<string, string>();
  for (const key of Object.keys(obj)) {
    const fullKey = prefix ? `${prefix}.${key}` : key;
    const value = obj[key];
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      for (const [k, v] of getLeafMap(value as Record<string, unknown>, fullKey)) {
        map.set(k, v);
      }
    } else {
      map.set(fullKey, typeof value === 'string' ? value : JSON.stringify(value));
    }
  }
  return map;
}

function baseKeySet(keys: Iterable<string>): Set<string> {
  const out = new Set<string>();
  for (const key of keys) {
    out.add(key.replace(PLURAL_SUFFIX_RE, ''));
  }
  return out;
}

function extractPlaceholders(value: string): string[] {
  const found = new Set<string>();
  for (const match of value.matchAll(PLACEHOLDER_RE)) {
    found.add(match[1]);
  }
  return [...found].sort();
}

function placeholdersByBaseKey(leafMap: Map<string, string>): Map<string, string> {
  const result = new Map<string, Set<string>>();
  for (const [key, value] of leafMap) {
    const base = key.replace(PLURAL_SUFFIX_RE, '');
    const set = result.get(base) ?? new Set<string>();
    for (const ph of extractPlaceholders(value)) {
      set.add(ph);
    }
    result.set(base, set);
  }
  return new Map([...result.entries()].map(([k, v]) => [k, [...v].sort().join(',')]));
}

function loadJson(filePath: string): Record<string, unknown> | null {
  if (!existsSync(filePath)) return null;
  try {
    return JSON.parse(readFileSync(filePath, 'utf-8'));
  } catch {
    console.error(`${RED}  Failed to parse: ${filePath}${RESET}`);
    return null;
  }
}

function compareFiles(): void {
  const baseDir = join(LOCALES_DIR, BASE_LOCALE);
  if (!existsSync(baseDir)) {
    console.error(`${RED}Missing base locale directory: ${BASE_LOCALE}${RESET}`);
    process.exit(1);
  }

  const baseFiles = readdirSync(baseDir).filter((f) => f.endsWith('.json')).sort();
  let totalChecked = 0;
  let totalMismatches = 0;

  console.log(`\n${BOLD}i18n Key & Placeholder Alignment Check${RESET}`);
  console.log(`${GRAY}Comparing ${LOCALE_LANGUAGES.length} locales against ${BASE_LOCALE}/...\n${RESET}`);

  for (const file of baseFiles) {
    const baseData = loadJson(join(baseDir, file));
    if (!baseData) {
      totalMismatches++;
      continue;
    }
    const baseLeafs = getLeafMap(baseData);
    const baseKeys = baseKeySet(baseLeafs.keys());
    const basePlaceholders = placeholdersByBaseKey(baseLeafs);
    const zhData = loadJson(join(LOCALES_DIR, 'zh', file));
    const zhPlaceholders = zhData ? placeholdersByBaseKey(getLeafMap(zhData)) : new Map<string, string>();

    let fileHasIssue = false;
    totalChecked++;

    for (const locale of LOCALE_LANGUAGES) {
      if (locale === BASE_LOCALE) continue;
      const targetPath = join(LOCALES_DIR, locale, file);
      const targetData = loadJson(targetPath);
      if (!targetData) {
        console.log(`${RED}  MISSING${RESET} ${locale}/${file}`);
        fileHasIssue = true;
        continue;
      }

      const targetLeafs = getLeafMap(targetData);
      const targetKeys = baseKeySet(targetLeafs.keys());
      const targetPlaceholders = placeholdersByBaseKey(targetLeafs);

      const missing = [...baseKeys].filter((k) => !targetKeys.has(k)).sort();
      const extra = [...targetKeys].filter((k) => !baseKeys.has(k)).sort();
      const placeholderDrift: string[] = [];

      for (const baseKey of baseKeys) {
        if (!targetKeys.has(baseKey)) continue;
        const allowed = new Set(
          [
            ...(basePlaceholders.get(baseKey) ?? '').split(','),
            ...(zhPlaceholders.get(baseKey) ?? '').split(','),
          ].filter(Boolean),
        );
        const actual = (targetPlaceholders.get(baseKey) ?? '').split(',').filter(Boolean);
        const unexpected = actual.filter((ph) => !allowed.has(ph));
        const enReq = (basePlaceholders.get(baseKey) ?? '').split(',').filter(Boolean);
        const zhReq = (zhPlaceholders.get(baseKey) ?? '').split(',').filter(Boolean);
        const actualSet = new Set(actual);
        const matchesEn = enReq.every((ph) => actualSet.has(ph));
        const matchesZh = zhReq.every((ph) => actualSet.has(ph));
        if (unexpected.length > 0 || (!matchesEn && !matchesZh)) {
          placeholderDrift.push(
            `${baseKey} (expected [${enReq.join(',')}] or [${zhReq.join(',')}], got [${actual.join(',')}])`,
          );
        }
      }

      if (missing.length > 0 || extra.length > 0 || placeholderDrift.length > 0) {
        fileHasIssue = true;
        console.log(`${RED}  MISMATCH${RESET} ${locale}/${file}`);
        for (const k of missing) {
          console.log(`${YELLOW}    missing: ${k}${RESET}`);
        }
        for (const k of extra) {
          console.log(`${YELLOW}    extra:   ${k}${RESET}`);
        }
        for (const msg of placeholderDrift) {
          console.log(`${YELLOW}    placeholder drift: ${msg}${RESET}`);
        }
      }
    }

    if (!fileHasIssue) {
      console.log(`${GREEN}  OK${RESET}      ${file} (${baseKeys.size} base keys × ${LOCALE_LANGUAGES.length} locales)`);
    } else {
      totalMismatches++;
    }
  }

  console.log(`\n${BOLD}Summary${RESET}`);
  console.log(`  Files checked: ${totalChecked}`);
  console.log(`  Locales:       ${LOCALE_LANGUAGES.join(', ')}`);
  console.log(
    `  Result: ${
      totalMismatches === 0
        ? `${GREEN}All keys & placeholders aligned${RESET}`
        : `${RED}${totalMismatches} file(s) with mismatches${RESET}`
    }\n`,
  );

  process.exit(totalMismatches > 0 ? 1 : 0);
}

compareFiles();
