/**
 * Cached `Intl.NumberFormat` and `Intl.DateTimeFormat` instances.
 *
 * Constructing `new Intl.*Format(...)` inside render loops or table cells is
 * ~50-70x slower than reusing a cached instance. Keys are bounded to prevent
 * unbounded memory growth across locales.
 */

const MAX_CACHE_ENTRIES = 64;
const numberFormatCache = new Map<string, Intl.NumberFormat>();
const dateTimeFormatCache = new Map<string, Intl.DateTimeFormat>();

function getOrCreate<T>(cache: Map<string, T>, key: string, create: () => T): T {
  const existing = cache.get(key);
  if (existing) return existing;
  if (cache.size >= MAX_CACHE_ENTRIES) {
    const oldest = cache.keys().next().value;
    if (oldest !== undefined) cache.delete(oldest);
  }
  const instance = create();
  cache.set(key, instance);
  return instance;
}

function optionsKey(locale: string | undefined, options?: Record<string, unknown>): string {
  const base = locale ?? "";
  if (!options) return base;
  const keys = Object.keys(options).sort();
  let key = base;
  for (let i = 0; i < keys.length; i += 1) {
    const k = keys[i];
    const v = options[k];
    if (v !== undefined) {
      key += `|${k}=${String(v)}`;
    }
  }
  return key;
}

export function getNumberFormat(
  locale?: string,
  options?: Intl.NumberFormatOptions,
): Intl.NumberFormat {
  const key = optionsKey(locale, options as Record<string, unknown> | undefined);
  return getOrCreate(numberFormatCache, key, () => new Intl.NumberFormat(locale, options));
}

export function getDateTimeFormat(
  locale?: string,
  options?: Intl.DateTimeFormatOptions,
): Intl.DateTimeFormat {
  const key = optionsKey(locale, options as Record<string, unknown> | undefined);
  return getOrCreate(dateTimeFormatCache, key, () => new Intl.DateTimeFormat(locale, options));
}
