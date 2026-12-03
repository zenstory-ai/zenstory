/**
 * Muted one-line note for a failed / partial edit that a later edit in the same
 * round repaired; expands to show the original card.
 *
 * @module components/chat/RecoveredEditNote
 */

import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { CheckCircle2, ChevronDown } from 'lucide-react';
import { AnimatedCollapse } from '../ui/AnimatedCollapse';

export const RecoveredEditNote: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { t } = useTranslation(['chat']);
  const [expanded, setExpanded] = useState(false);

  return (
    <div data-testid="recovered-edit-note" className="max-w-full">
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        aria-expanded={expanded}
        className="inline-flex max-w-full min-h-11 md:min-h-7 items-center gap-1.5 rounded-lg px-2 py-1 text-left text-xs text-[hsl(var(--text-tertiary))] hover:bg-[hsl(var(--bg-tertiary)/0.75)] hover:text-[hsl(var(--text-primary))] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-[hsl(var(--accent-primary))]"
      >
        <CheckCircle2 size={12} className="shrink-0 opacity-80" aria-hidden="true" />
        <span className="min-w-0 truncate">{t('tool.editRecovered', { ns: 'chat' })}</span>
        <ChevronDown
          size={12}
          aria-hidden="true"
          className={`shrink-0 opacity-75 motion-chevron ${expanded ? 'rotate-180' : ''}`}
        />
      </button>
      <AnimatedCollapse open={expanded} fast>
        <div className="mt-1.5 pl-2.5 border-l border-[hsl(var(--separator-color))]">{children}</div>
      </AnimatedCollapse>
    </div>
  );
};
