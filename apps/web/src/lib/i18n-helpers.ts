/**
 * Internationalization (i18n) helper utilities.
 *
 * Provides utility functions for managing and retrieving locale settings
 * used throughout the application for language and region-specific formatting.
 *
 * @module lib/i18n-helpers
 */

import i18next from 'i18next';
import {
  getBcp47Locale,
  isRtlLocale,
  isZhLocale,
  LOCALE_LANGUAGES,
  LOCALE_METADATA,
  resolveSupportedLocale,
  type LocaleLanguage,
} from './localeNamespaces';

export type SupportedLocale = LocaleLanguage;
export { isRtlLocale, isZhLocale, LOCALE_LANGUAGES, LOCALE_METADATA, resolveSupportedLocale };

/**
 * Default locale used when no preference is stored or detected.
 *
 * Falls back to English so unsupported non-Chinese readers never get
 * silently routed to Chinese.
 */
export const DEFAULT_LOCALE: SupportedLocale = 'en';

/**
 * Get the current locale setting.
 *
 * Prefers the active `i18next` language first, then reads 'zenstory-language'
 * from localStorage, and falls back to DEFAULT_LOCALE ('en').
 */
export function getLocale(): SupportedLocale {
  const active = (i18next.resolvedLanguage || i18next.language || '').trim();
  if (active) {
    return normalizeLocale(active);
  }

  try {
    const storedLocale = (localStorage.getItem('zenstory-language') || '').trim();
    if (storedLocale) {
      return normalizeLocale(storedLocale);
    }
  } catch {
    // Ignore storage access errors and fall back to default locale.
  }

  return DEFAULT_LOCALE;
}

/**
 * Persist and activate a new UI locale when it differs from the current one.
 */
export async function switchLocale(
  i18n: { changeLanguage: (lng: string) => Promise<unknown> },
  currentLanguage: SupportedLocale,
  nextLanguage: SupportedLocale,
): Promise<void> {
  if (currentLanguage === nextLanguage) return;

  try {
    localStorage.setItem('zenstory-language', nextLanguage);
  } catch {
    // Ignore storage access errors and still update active session language.
  }

  await i18n.changeLanguage(nextLanguage);
}

/**
 * Get the full BCP 47 locale code for date/time/number formatting.
 */
export function getLocaleCode(language?: string | null): string {
  return getBcp47Locale(language ?? getLocale());
}

/**
 * Normalize an i18n language string (e.g. "zh-CN", "zh-TW", "pt-BR", "id-ID")
 * to a canonical supported locale code, falling back to `'en'`.
 */
export function normalizeLocale(language: string | null | undefined): SupportedLocale {
  return resolveSupportedLocale(language) ?? DEFAULT_LOCALE;
}
