import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Check, ChevronDown, Globe } from 'lucide-react';
import {
  LOCALE_LANGUAGES,
  LOCALE_METADATA,
  normalizeLocale,
  switchLocale,
  type SupportedLocale,
} from '../lib/i18n-helpers';

interface LanguageSwitcherProps {
  className?: string;
  variant?: 'icon' | 'full';
}

export const LanguageSwitcher = ({ className = '', variant = 'icon' }: LanguageSwitcherProps) => {
  const { i18n, t } = useTranslation(['common']);
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const buttonRef = useRef<HTMLButtonElement | null>(null);

  const currentLocale = normalizeLocale(i18n.resolvedLanguage || i18n.language);
  const currentMeta = LOCALE_METADATA[currentLocale];
  const selectLabel = t('common:language.select', { defaultValue: 'Select language' });
  const accessibleLabel = `${currentMeta.nativeName} · ${selectLabel}`;

  useEffect(() => {
    if (!open) return;

    const handleClickOutside = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false);
        buttonRef.current?.focus();
      }
    };

    document.addEventListener('mousedown', handleClickOutside);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [open]);

  const handleSelect = (nextLocale: SupportedLocale) => {
    setOpen(false);
    void switchLocale(i18n, currentLocale, nextLocale);
  };

  const triggerClass =
    variant === 'full'
      ? `flex items-center gap-2 px-3 py-1.5 rounded-lg hover:bg-[hsl(var(--bg-tertiary))] transition-colors text-[hsl(var(--text-secondary))] hover:text-[hsl(var(--text-primary))] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary)/0.6)] ${className}`
      : `flex min-h-11 min-w-11 md:min-h-8 md:min-w-8 items-center justify-center gap-1 md:gap-1.5 px-1.5 md:px-2 py-0.5 md:py-1 rounded-lg hover:bg-[hsl(var(--bg-tertiary))] transition-colors text-[hsl(var(--text-secondary))] hover:text-[hsl(var(--text-primary))] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary)/0.6)] focus-visible:ring-offset-2 focus-visible:ring-offset-[hsl(var(--bg-primary))] ${className}`;

  return (
    <div ref={containerRef} className="relative inline-flex">
      <button
        ref={buttonRef}
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={accessibleLabel}
        title={selectLabel}
        data-testid="language-switcher-trigger"
        className={triggerClass}
      >
        <Globe size={variant === 'full' ? 16 : 14} className={variant === 'full' ? '' : 'w-3.5 h-3.5 md:w-4 md:h-4'} />
        <span className={variant === 'full' ? 'text-sm' : 'text-xs md:text-sm font-medium'}>
          {variant === 'full' ? currentMeta.nativeName : currentMeta.shortLabel}
        </span>
        <ChevronDown
          size={12}
          aria-hidden="true"
          className={`transition-transform duration-150 ${open ? 'rotate-180' : ''}`}
        />
      </button>

      {open && (
        <div
          role="menu"
          aria-label={selectLabel}
          data-testid="language-switcher-menu"
          className="absolute right-0 top-full mt-1.5 w-48 max-h-96 overflow-y-auto rounded-xl border border-[hsl(var(--border-color))] bg-[hsl(var(--bg-secondary))] p-1 shadow-xl z-[1200]"
        >
          {LOCALE_LANGUAGES.map((code) => {
            const meta = LOCALE_METADATA[code];
            const isActive = code === currentLocale;
            return (
              <button
                key={code}
                type="button"
                role="menuitemradio"
                aria-checked={isActive}
                data-testid={`language-option-${code}`}
                onClick={() => handleSelect(code)}
                className={`w-full flex items-center justify-between gap-2 px-2.5 py-2 rounded-lg text-sm text-left transition-colors ${
                  isActive
                    ? 'bg-[hsl(var(--accent-primary)/0.14)] text-[hsl(var(--accent-primary))] font-medium'
                    : 'text-[hsl(var(--text-primary))] hover:bg-[hsl(var(--bg-tertiary))]'
                }`}
              >
                <span lang={meta.bcp47} dir={meta.dir} className="truncate">
                  {meta.nativeName}
                </span>
                {isActive && <Check size={14} className="shrink-0" aria-hidden="true" />}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
};
