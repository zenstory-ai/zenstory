import { useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { PublicHeader } from './PublicHeader';

export interface LegalSectionConfig {
  key: string;
  bullet?: 'dot' | 'check';
  itemsKey?: string;
  boxedContent?: boolean;
  cardSubsections?: string[];
  plainSubsections?: string[];
  numberedMeasuresKey?: string;
  noteKey?: string;
  extraCardKey?: string;
  emailKey?: string;
}

interface LegalDocumentPageProps {
  titleKey: string;
  lastUpdatedKey: string;
  sectionsPrefix: string;
  sections: LegalSectionConfig[];
}

export function LegalDocumentPage({
  titleKey,
  lastUpdatedKey,
  sectionsPrefix,
  sections,
}: LegalDocumentPageProps) {
  const { t } = useTranslation('privacy');

  useEffect(() => {
    window.scrollTo(0, 0);
  }, []);

  const readItems = (key: string) => t(key, { returnObjects: true }) as string[];

  return (
    <div className="min-h-screen bg-[hsl(var(--bg-primary))] flex flex-col">
      <PublicHeader variant="home" maxWidth="max-w-6xl" />
      <main className="flex-1 max-w-4xl mx-auto px-4 py-12">
        <div className="bg-[hsl(var(--bg-secondary))] rounded-2xl shadow-xl p-8 md:p-12">
          <div className="mb-12 pb-6 border-b border-[hsl(var(--border-color))]">
            <h1 className="text-4xl font-bold text-[hsl(var(--text-primary))] mb-4">{t(titleKey)}</h1>
            <p className="text-[hsl(var(--text-secondary))] text-sm">{t(lastUpdatedKey)}</p>
          </div>

          {sections.map((section, idx) => {
            const base = `${sectionsPrefix}.${section.key}`;
            const isLast = idx === sections.length - 1;
            const hasSubBlocks = Boolean(section.cardSubsections || section.plainSubsections || section.noteKey || section.extraCardKey);
            const hasBody = !section.itemsKey || Boolean(section.cardSubsections || section.plainSubsections || section.numberedMeasuresKey || section.noteKey || section.bullet === 'check');

            return (
              <section key={section.key} className={isLast ? 'mb-8' : 'mb-12'}>
                <h2 className="text-2xl font-bold text-[hsl(var(--text-primary))] mb-4">{t(`${base}.title`)}</h2>
                <div className={`pl-4${hasSubBlocks ? ' space-y-6' : ''}`}>
                  {section.boxedContent ? (
                    <div className="bg-[hsl(var(--bg-tertiary))] border border-[hsl(var(--border-color))] rounded-lg p-4">
                      <p className="text-[hsl(var(--text-primary))] leading-relaxed">{t(`${base}.content`)}</p>
                    </div>
                  ) : hasBody && (!section.itemsKey || section.key !== 'userResponsibilities') ? (
                    <p
                      className={`text-[hsl(var(--text-primary))] leading-relaxed${
                        section.emailKey ? ' mb-3' : section.itemsKey || section.numberedMeasuresKey ? ' mb-4' : ''
                      }`}
                    >
                      {t(`${base}.content`)}
                    </p>
                  ) : null}

                  {section.itemsKey && (
                    <ul className="space-y-2">
                      {readItems(`${base}.${section.itemsKey}`).map((item, i) => (
                        <li key={i} className="flex items-start gap-2 text-[hsl(var(--text-primary))]">
                          <span className="text-[hsl(var(--text-secondary))] mt-1">{section.bullet === 'dot' ? '•' : '✓'}</span>
                          <span>{item}</span>
                        </li>
                      ))}
                    </ul>
                  )}

                  {section.cardSubsections && (
                    <div className="grid gap-4">
                      {section.cardSubsections.map((sub) => (
                        <div key={sub} className="bg-[hsl(var(--bg-tertiary))] rounded-xl p-5">
                          <h3 className="font-semibold text-[hsl(var(--text-primary))] mb-3">{t(`${base}.subsections.${sub}.title`)}</h3>
                          <ul className="space-y-2">
                            {readItems(`${base}.subsections.${sub}.items`).map((item, i) => (
                              <li key={i} className="flex items-start gap-2 text-[hsl(var(--text-primary))] text-sm">
                                <span className="text-[hsl(var(--text-secondary))] mt-1">•</span>
                                <span>{item}</span>
                              </li>
                            ))}
                          </ul>
                        </div>
                      ))}
                    </div>
                  )}

                  {section.plainSubsections && (
                    <div className="space-y-4">
                      {section.plainSubsections.map((sub) => (
                        <div key={sub}>
                          <h3 className="font-semibold text-[hsl(var(--text-primary))] mb-2">{t(`${base}.subsections.${sub}.title`)}</h3>
                          <p className="text-[hsl(var(--text-primary))] leading-relaxed text-sm">{t(`${base}.subsections.${sub}.content`)}</p>
                        </div>
                      ))}
                    </div>
                  )}

                  {section.numberedMeasuresKey && (
                    <div className="grid md:grid-cols-2 gap-3">
                      {readItems(`${base}.${section.numberedMeasuresKey}`).map((item, i) => (
                        <div key={i} className="bg-[hsl(var(--bg-tertiary))] rounded-lg p-4 flex items-start gap-3">
                          <span className="flex items-center justify-center w-6 h-6 rounded bg-[hsl(var(--bg-card))] text-[hsl(var(--text-secondary))] text-sm font-bold flex-shrink-0">
                            {i + 1}
                          </span>
                          <span className="text-[hsl(var(--text-primary))] text-sm leading-snug">{item}</span>
                        </div>
                      ))}
                    </div>
                  )}

                  {section.noteKey && (
                    <p className="text-[hsl(var(--text-secondary))] text-sm italic">{t(`${base}.${section.noteKey}`)}</p>
                  )}

                  {section.extraCardKey && (
                    <div className="bg-[hsl(var(--bg-tertiary))] rounded-xl p-5">
                      <h3 className="font-semibold text-[hsl(var(--text-primary))] mb-3">{t(`${base}.${section.extraCardKey}.title`)}</h3>
                      <p className="text-[hsl(var(--text-primary))] leading-relaxed text-sm">{t(`${base}.${section.extraCardKey}.content`)}</p>
                    </div>
                  )}

                  {section.emailKey && (
                    <p className="text-[hsl(var(--text-primary))] font-medium">{t(`${base}.${section.emailKey}`)}</p>
                  )}
                </div>
              </section>
            );
          })}
        </div>
      </main>
    </div>
  );
}
