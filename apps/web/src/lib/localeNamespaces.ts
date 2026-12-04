/**
 * Single source of truth for i18n locale namespace splitting.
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
export const LOCALE_LANGUAGES = ['zh', 'en'] as const;
export type LocaleLanguage = (typeof LOCALE_LANGUAGES)[number];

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
