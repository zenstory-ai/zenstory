/**
 * Notice for a steering note the AI never saw: the round drained it only after its last step
 * (or ended first). The author decides what to do with it; nothing is sent automatically.
 *
 * @module components/chat/SteeringUnseenNote
 */

import React from 'react';
import { useTranslation } from 'react-i18next';

export const SteeringUnseenNote: React.FC<{
  /** The steering text; shown when `showText` (the live notice has no user bubble). */
  text: string;
  showText?: boolean;
  /** Put the text back into the composer (never sends it). */
  onReturnToInput?: (text: string) => void;
}> = ({ text, showText = false, onReturnToInput }) => {
  const { t } = useTranslation(['chat']);
  return (
    <div
      data-testid="chat-steering-unseen-note"
      role="status"
      className="mt-1 text-xs text-[hsl(var(--text-secondary))]"
    >
      {showText && (
        <p className="mb-0.5 line-clamp-2 break-words text-[hsl(var(--text-primary))]">{text}</p>
      )}
      <span>{t('chat:input.steerUnseen')}</span>
      {onReturnToInput && (
        <button
          type="button"
          data-testid="chat-steering-unseen-return"
          onClick={() => onReturnToInput(text)}
          className="ml-2 rounded-sm text-[hsl(var(--accent-primary))] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary))] focus-visible:ring-offset-1 focus-visible:ring-offset-[hsl(var(--bg-primary))]"
        >
          {t('chat:input.steerUnseenReturn')}
        </button>
      )}
    </div>
  );
};
