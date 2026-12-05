import type {
  BackendModule,
  InitOptions,
  ReadCallback,
  ResourceKey,
  ResourceLanguage,
  Services,
} from 'i18next';
import {
  resolveSupportedLocale,
  type LazyLocaleNamespace,
  type LocaleLanguage,
} from './localeNamespaces';

export type LocaleBundle = ResourceLanguage;
export type LocaleBundleLoaders = Partial<Record<LocaleLanguage, () => Promise<LocaleBundle>>>;
export type LazyNamespaceLoaders = Partial<
  Record<
    LocaleLanguage,
    Partial<Record<LazyLocaleNamespace | string, () => Promise<ResourceKey>>>
  >
>;

const defaultCoreLoaders: Record<LocaleLanguage, () => Promise<LocaleBundle>> = {
  zh: async () => (await import('virtual:zenstory-locale-zh-core')).default,
  'zh-TW': async () => (await import('virtual:zenstory-locale-zh-TW-core')).default,
  en: async () => (await import('virtual:zenstory-locale-en-core')).default,
  id: async () => (await import('virtual:zenstory-locale-id-core')).default,
  pt: async () => (await import('virtual:zenstory-locale-pt-core')).default,
  es: async () => (await import('virtual:zenstory-locale-es-core')).default,
  ru: async () => (await import('virtual:zenstory-locale-ru-core')).default,
  ja: async () => (await import('virtual:zenstory-locale-ja-core')).default,
  ko: async () => (await import('virtual:zenstory-locale-ko-core')).default,
  vi: async () => (await import('virtual:zenstory-locale-vi-core')).default,
};

const defaultLazyLoaders: Record<
  LocaleLanguage,
  Record<LazyLocaleNamespace, () => Promise<ResourceKey>>
> = {
  zh: {
    admin: async () => (await import('virtual:zenstory-locale-zh-admin')).default,
    chat: async () => (await import('virtual:zenstory-locale-zh-chat')).default,
    docs: async () => (await import('virtual:zenstory-locale-zh-docs')).default,
    editor: async () => (await import('virtual:zenstory-locale-zh-editor')).default,
    materials: async () => (await import('virtual:zenstory-locale-zh-materials')).default,
    privacy: async () => (await import('virtual:zenstory-locale-zh-privacy')).default,
    settings: async () => (await import('virtual:zenstory-locale-zh-settings')).default,
    skills: async () => (await import('virtual:zenstory-locale-zh-skills')).default,
    versions: async () => (await import('virtual:zenstory-locale-zh-versions')).default,
  },
  'zh-TW': {
    admin: async () => (await import('virtual:zenstory-locale-zh-TW-admin')).default,
    chat: async () => (await import('virtual:zenstory-locale-zh-TW-chat')).default,
    docs: async () => (await import('virtual:zenstory-locale-zh-TW-docs')).default,
    editor: async () => (await import('virtual:zenstory-locale-zh-TW-editor')).default,
    materials: async () => (await import('virtual:zenstory-locale-zh-TW-materials')).default,
    privacy: async () => (await import('virtual:zenstory-locale-zh-TW-privacy')).default,
    settings: async () => (await import('virtual:zenstory-locale-zh-TW-settings')).default,
    skills: async () => (await import('virtual:zenstory-locale-zh-TW-skills')).default,
    versions: async () => (await import('virtual:zenstory-locale-zh-TW-versions')).default,
  },
  en: {
    admin: async () => (await import('virtual:zenstory-locale-en-admin')).default,
    chat: async () => (await import('virtual:zenstory-locale-en-chat')).default,
    docs: async () => (await import('virtual:zenstory-locale-en-docs')).default,
    editor: async () => (await import('virtual:zenstory-locale-en-editor')).default,
    materials: async () => (await import('virtual:zenstory-locale-en-materials')).default,
    privacy: async () => (await import('virtual:zenstory-locale-en-privacy')).default,
    settings: async () => (await import('virtual:zenstory-locale-en-settings')).default,
    skills: async () => (await import('virtual:zenstory-locale-en-skills')).default,
    versions: async () => (await import('virtual:zenstory-locale-en-versions')).default,
  },
  id: {
    admin: async () => (await import('virtual:zenstory-locale-id-admin')).default,
    chat: async () => (await import('virtual:zenstory-locale-id-chat')).default,
    docs: async () => (await import('virtual:zenstory-locale-id-docs')).default,
    editor: async () => (await import('virtual:zenstory-locale-id-editor')).default,
    materials: async () => (await import('virtual:zenstory-locale-id-materials')).default,
    privacy: async () => (await import('virtual:zenstory-locale-id-privacy')).default,
    settings: async () => (await import('virtual:zenstory-locale-id-settings')).default,
    skills: async () => (await import('virtual:zenstory-locale-id-skills')).default,
    versions: async () => (await import('virtual:zenstory-locale-id-versions')).default,
  },
  pt: {
    admin: async () => (await import('virtual:zenstory-locale-pt-admin')).default,
    chat: async () => (await import('virtual:zenstory-locale-pt-chat')).default,
    docs: async () => (await import('virtual:zenstory-locale-pt-docs')).default,
    editor: async () => (await import('virtual:zenstory-locale-pt-editor')).default,
    materials: async () => (await import('virtual:zenstory-locale-pt-materials')).default,
    privacy: async () => (await import('virtual:zenstory-locale-pt-privacy')).default,
    settings: async () => (await import('virtual:zenstory-locale-pt-settings')).default,
    skills: async () => (await import('virtual:zenstory-locale-pt-skills')).default,
    versions: async () => (await import('virtual:zenstory-locale-pt-versions')).default,
  },
  es: {
    admin: async () => (await import('virtual:zenstory-locale-es-admin')).default,
    chat: async () => (await import('virtual:zenstory-locale-es-chat')).default,
    docs: async () => (await import('virtual:zenstory-locale-es-docs')).default,
    editor: async () => (await import('virtual:zenstory-locale-es-editor')).default,
    materials: async () => (await import('virtual:zenstory-locale-es-materials')).default,
    privacy: async () => (await import('virtual:zenstory-locale-es-privacy')).default,
    settings: async () => (await import('virtual:zenstory-locale-es-settings')).default,
    skills: async () => (await import('virtual:zenstory-locale-es-skills')).default,
    versions: async () => (await import('virtual:zenstory-locale-es-versions')).default,
  },
  ru: {
    admin: async () => (await import('virtual:zenstory-locale-ru-admin')).default,
    chat: async () => (await import('virtual:zenstory-locale-ru-chat')).default,
    docs: async () => (await import('virtual:zenstory-locale-ru-docs')).default,
    editor: async () => (await import('virtual:zenstory-locale-ru-editor')).default,
    materials: async () => (await import('virtual:zenstory-locale-ru-materials')).default,
    privacy: async () => (await import('virtual:zenstory-locale-ru-privacy')).default,
    settings: async () => (await import('virtual:zenstory-locale-ru-settings')).default,
    skills: async () => (await import('virtual:zenstory-locale-ru-skills')).default,
    versions: async () => (await import('virtual:zenstory-locale-ru-versions')).default,
  },
  ja: {
    admin: async () => (await import('virtual:zenstory-locale-ja-admin')).default,
    chat: async () => (await import('virtual:zenstory-locale-ja-chat')).default,
    docs: async () => (await import('virtual:zenstory-locale-ja-docs')).default,
    editor: async () => (await import('virtual:zenstory-locale-ja-editor')).default,
    materials: async () => (await import('virtual:zenstory-locale-ja-materials')).default,
    privacy: async () => (await import('virtual:zenstory-locale-ja-privacy')).default,
    settings: async () => (await import('virtual:zenstory-locale-ja-settings')).default,
    skills: async () => (await import('virtual:zenstory-locale-ja-skills')).default,
    versions: async () => (await import('virtual:zenstory-locale-ja-versions')).default,
  },
  ko: {
    admin: async () => (await import('virtual:zenstory-locale-ko-admin')).default,
    chat: async () => (await import('virtual:zenstory-locale-ko-chat')).default,
    docs: async () => (await import('virtual:zenstory-locale-ko-docs')).default,
    editor: async () => (await import('virtual:zenstory-locale-ko-editor')).default,
    materials: async () => (await import('virtual:zenstory-locale-ko-materials')).default,
    privacy: async () => (await import('virtual:zenstory-locale-ko-privacy')).default,
    settings: async () => (await import('virtual:zenstory-locale-ko-settings')).default,
    skills: async () => (await import('virtual:zenstory-locale-ko-skills')).default,
    versions: async () => (await import('virtual:zenstory-locale-ko-versions')).default,
  },
  vi: {
    admin: async () => (await import('virtual:zenstory-locale-vi-admin')).default,
    chat: async () => (await import('virtual:zenstory-locale-vi-chat')).default,
    docs: async () => (await import('virtual:zenstory-locale-vi-docs')).default,
    editor: async () => (await import('virtual:zenstory-locale-vi-editor')).default,
    materials: async () => (await import('virtual:zenstory-locale-vi-materials')).default,
    privacy: async () => (await import('virtual:zenstory-locale-vi-privacy')).default,
    settings: async () => (await import('virtual:zenstory-locale-vi-settings')).default,
    skills: async () => (await import('virtual:zenstory-locale-vi-skills')).default,
    versions: async () => (await import('virtual:zenstory-locale-vi-versions')).default,
  },
};

/**
 * i18next backend that loads one code-split core bundle per language upfront
 * and fetches heavy/route-specific namespaces on demand as separate chunks.
 */
export class LocaleBundleBackend implements BackendModule {
  readonly type = 'backend' as const;
  private readonly pendingCore = new Map<LocaleLanguage, Promise<LocaleBundle>>();
  private readonly pendingLazy = new Map<string, Promise<ResourceKey>>();
  private readonly coreLoaders: LocaleBundleLoaders;
  private readonly lazyLoaders: LazyNamespaceLoaders;

  constructor(
    coreLoaders: LocaleBundleLoaders = defaultCoreLoaders,
    lazyLoaders: LazyNamespaceLoaders = defaultLazyLoaders,
  ) {
    this.coreLoaders = coreLoaders;
    this.lazyLoaders = lazyLoaders;
  }

  init(_services: Services, _backendOptions: object, _i18nextOptions: InitOptions): void {}

  read(language: string, namespace: string, callback: ReadCallback): void {
    const normalizedLanguage = resolveSupportedLocale(language);
    const coreLoader = normalizedLanguage ? this.coreLoaders[normalizedLanguage] : undefined;
    if (!normalizedLanguage || !coreLoader) {
      callback(new Error(`Unsupported translation language: ${language}`), null);
      return;
    }

    const lazyLoader = this.lazyLoaders[normalizedLanguage]?.[namespace];
    if (lazyLoader) {
      const cacheKey = `${normalizedLanguage}:${namespace}`;
      let pending = this.pendingLazy.get(cacheKey);
      if (!pending) {
        pending = lazyLoader().catch((error: unknown) => {
          this.pendingLazy.delete(cacheKey);
          throw error;
        });
        this.pendingLazy.set(cacheKey, pending);
      }

      void pending.then(
        (resource) => callback(null, resource),
        // `true` marks a transient backend failure, so i18next leaves this
        // language/namespace reloadable instead of permanently caching failure.
        (error: unknown) => callback(error instanceof Error ? error : new Error(String(error)), true),
      );
      return;
    }

    let pending = this.pendingCore.get(normalizedLanguage);
    if (!pending) {
      pending = coreLoader().catch((error: unknown) => {
        this.pendingCore.delete(normalizedLanguage);
        throw error;
      });
      this.pendingCore.set(normalizedLanguage, pending);
    }

    void pending.then(
      (bundle) => {
        if (!Object.prototype.hasOwnProperty.call(bundle, namespace)) {
          callback(new Error(`Unknown translation namespace: ${language}/${namespace}`), null);
          return;
        }
        callback(null, bundle[namespace]);
      },
      // `true` marks a transient backend failure, so i18next leaves this
      // language/namespace reloadable instead of permanently caching failure.
      (error: unknown) => callback(error instanceof Error ? error : new Error(String(error)), true),
    );
  }
}
