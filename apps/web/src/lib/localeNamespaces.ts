/**
 * Single source of truth for i18n locales, metadata, and namespace splitting.
 *
 * - CORE_LOCALE_NAMESPACES: bundled into `virtual:zenstory-locale-{lang}-core`
 *   and loaded upfront on initial boot. Includes namespaces needed for public
 *   routes, auth, dashboard shell, error handling, onboarding guard, and small
 *   always-available modals (`project`).
 * - LAZY_LOCALE_NAMESPACES: each emitted as its own code-split virtual module
 *   `virtual:zenstory-locale-{lang}-{ns}` and fetched on demand when its route
 *   or Suspense-wrapped pane/modal mounts (`ProjectEditor`, `SettingsDialog`,
 *   `FileVersionHistory`, Admin, Materials, Skills, Docs, Privacy).
 */
export const LOCALE_LANGUAGES = [
  'zh',
  'zh-TW',
  'en',
  'id',
  'pt',
  'es',
  'ru',
  'ja',
  'ko',
  'vi',
] as const;

export type LocaleLanguage = (typeof LOCALE_LANGUAGES)[number];

export interface LocaleMeta {
  code: LocaleLanguage;
  /** Native endonym displayed in language selectors so speakers always recognize their language. */
  nativeName: string;
  /** Compact badge label for tight spaces (e.g. mobile/sidebar header). */
  shortLabel: string;
  /** Full BCP 47 tag for `<html lang>` and `Intl` formatters. */
  bcp47: string;
  /** Text direction for `<html dir>`. */
  dir: 'ltr' | 'rtl';
}

export const LOCALE_METADATA: Record<LocaleLanguage, LocaleMeta> = {
  zh: { code: 'zh', nativeName: '简体中文', shortLabel: '简中', bcp47: 'zh-CN', dir: 'ltr' },
  'zh-TW': { code: 'zh-TW', nativeName: '繁體中文', shortLabel: '繁中', bcp47: 'zh-TW', dir: 'ltr' },
  en: { code: 'en', nativeName: 'English', shortLabel: 'EN', bcp47: 'en-US', dir: 'ltr' },
  id: { code: 'id', nativeName: 'Bahasa Indonesia', shortLabel: 'ID', bcp47: 'id-ID', dir: 'ltr' },
  pt: { code: 'pt', nativeName: 'Português', shortLabel: 'PT', bcp47: 'pt-BR', dir: 'ltr' },
  es: { code: 'es', nativeName: 'Español', shortLabel: 'ES', bcp47: 'es-ES', dir: 'ltr' },
  ru: { code: 'ru', nativeName: 'Русский', shortLabel: 'RU', bcp47: 'ru-RU', dir: 'ltr' },
  ja: { code: 'ja', nativeName: '日本語', shortLabel: '日本語', bcp47: 'ja-JP', dir: 'ltr' },
  ko: { code: 'ko', nativeName: '한국어', shortLabel: '한국어', bcp47: 'ko-KR', dir: 'ltr' },
  vi: { code: 'vi', nativeName: 'Tiếng Việt', shortLabel: 'VI', bcp47: 'vi-VN', dir: 'ltr' },
};

export const LOCALE_LANGUAGE_SET: ReadonlySet<string> = new Set(LOCALE_LANGUAGES);
export const RTL_LANGUAGES: ReadonlySet<LocaleLanguage> = new Set();

const ZH_HANT_TAGS = new Set(['zh-tw', 'zh-hk', 'zh-mo', 'zh-hant']);

/**
 * Resolve any BCP 47 / browser / account language string to a canonical supported
 * `LocaleLanguage`, or `null` if unsupported.
 *
 * Preserves Traditional Chinese variants (`zh-TW`, `zh-HK`, `zh-MO`, `zh-Hant*`)
 * as `'zh-TW'` while collapsing Simplified Chinese (`zh`, `zh-CN`, `zh-SG`, `zh-Hans`)
 * to `'zh'`.
 */
export function resolveSupportedLocale(raw: string | null | undefined): LocaleLanguage | null {
  if (!raw) return null;
  const cleaned = raw.trim().replace(/_/g, '-').toLowerCase();
  if (!cleaned) return null;

  if (
    ZH_HANT_TAGS.has(cleaned) ||
    cleaned.startsWith('zh-hant-') ||
    cleaned.startsWith('zh-tw-') ||
    cleaned.startsWith('zh-hk-') ||
    cleaned.startsWith('zh-mo-')
  ) {
    return 'zh-TW';
  }

  const primary = cleaned.split('-')[0];
  if (primary === 'zh') return 'zh';
  if (LOCALE_LANGUAGE_SET.has(primary)) {
    return primary as LocaleLanguage;
  }
  return null;
}

export function isZhLocale(raw: string | null | undefined): boolean {
  const resolved = resolveSupportedLocale(raw);
  return resolved === 'zh' || resolved === 'zh-TW';
}

export function isRtlLocale(raw: string | null | undefined): boolean {
  const resolved = resolveSupportedLocale(raw);
  return resolved !== null && RTL_LANGUAGES.has(resolved);
}

export function getBcp47Locale(raw: string | null | undefined): string {
  const resolved = resolveSupportedLocale(raw) ?? 'en';
  return LOCALE_METADATA[resolved].bcp47;
}

export const CORE_LOCALE_NAMESPACES = [
  'announcements',
  'auth',
  'common',
  'dashboard',
  'errors',
  'home',
  'onboarding',
  'project',
] as const;

export const LAZY_LOCALE_NAMESPACES = [
  'admin',
  'chat',
  'docs',
  'editor',
  'materials',
  'privacy',
  'settings',
  'skills',
  'versions',
] as const;

export type CoreLocaleNamespace = (typeof CORE_LOCALE_NAMESPACES)[number];
export type LazyLocaleNamespace = (typeof LAZY_LOCALE_NAMESPACES)[number];

export const LAZY_LOCALE_NAMESPACE_SET: ReadonlySet<string> = new Set(LAZY_LOCALE_NAMESPACES);
