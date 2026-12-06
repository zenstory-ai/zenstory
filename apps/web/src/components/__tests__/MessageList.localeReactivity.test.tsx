import { act, render, screen } from '@testing-library/react';
import { createInstance } from 'i18next';
import { I18nextProvider, initReactI18next } from 'react-i18next';
import { describe, expect, it, vi } from 'vitest';
import { MessageList, type Message } from '../MessageList';

vi.mock('../LazyMarkdown', () => {
  const SyncMarkdown = ({ children, className }: { children: string; className?: string }) => (
    <div className={className}>{children}</div>
  );
  return { LazyMarkdown: SyncMarkdown, default: SyncMarkdown };
});

vi.mock('../../contexts/AuthContext', () => ({
  useAuth: vi.fn(() => ({ user: null })),
}));

describe('MessageList language reactivity', () => {
  it('re-formats message timestamps immediately when UI language switches', async () => {
    const i18nInstance = createInstance();
    await i18nInstance.use(initReactI18next).init({
      lng: 'en',
      fallbackLng: 'en',
      resources: {
        en: { chat: {}, common: {} },
        ja: { chat: {}, common: {} },
      },
    });

    const timestamp = new Date(2026, 6, 15, 15, 5, 0);
    const messages: Message[] = [
      {
        id: 'msg-locale-1',
        role: 'user',
        content: 'Hello world',
        timestamp,
      },
    ];

    const expectedEn = new Intl.DateTimeFormat('en-US', {
      hour: '2-digit',
      minute: '2-digit',
    }).format(timestamp);
    const expectedJa = new Intl.DateTimeFormat('ja-JP', {
      hour: '2-digit',
      minute: '2-digit',
    }).format(timestamp);
    expect(expectedEn).not.toBe(expectedJa);

    const { container } = render(
      <I18nextProvider i18n={i18nInstance}>
        <MessageList messages={messages} />
      </I18nextProvider>,
    );

    expect(screen.getByText('Hello world')).toBeInTheDocument();
    expect(container.textContent).toContain(expectedEn);

    await act(async () => {
      await i18nInstance.changeLanguage('ja');
    });

    expect(container.textContent).toContain(expectedJa);
    expect(container.textContent).not.toContain(expectedEn);
  });
});
