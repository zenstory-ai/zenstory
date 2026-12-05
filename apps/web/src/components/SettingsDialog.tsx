/**
 * @fileoverview SettingsDialog component - Application settings modal with user profile and preferences.
 *
 * This component provides a comprehensive settings dialog with:
 * - **Profile tab**: User information display, avatar, and logout functionality
 * - **General tab**: Language selection (Chinese/English), theme mode (dark/light), accent color picker
 * - **Subscription tab**: Subscription status display and quota information with redeem code support
 *
 * The dialog features:
 * - Responsive layout (horizontal tabs on desktop, vertical on mobile)
 * - Click-outside-to-close functionality
 * - Real-time theme and language switching
 * - Integration with ThemeContext and AuthContext
 * - Support for subscription management via RedeemCodeModal
 * - Uses Modal component for accessibility and consistent styling
 *
 * @module components/SettingsDialog
 */

import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { User, Settings, Moon, Sun, LogOut, CreditCard, Key } from 'lucide-react';
import { useTheme } from '../contexts/ThemeContext';
import { useAuth } from '../contexts/AuthContext';
import { useIsMobile } from '../hooks/useMediaQuery';
import { useSlidingIndicator } from '../hooks/useSlidingIndicator';
import {
  LOCALE_LANGUAGES,
  LOCALE_METADATA,
  normalizeLocale,
  switchLocale,
  type SupportedLocale,
} from '../lib/i18n-helpers';
import Modal from './ui/Modal';
import { Button } from './ui/Button';
import { UserAvatar } from './UserMenu';
import { SubscriptionStatus } from './subscription/SubscriptionStatus';
import { QuotaBadge } from './subscription/QuotaBadge';
import { RedeemCodeModal } from './subscription/RedeemCodeModal';
import { AgentApiKeysPanel } from './settings/AgentApiKeysPanel';
import { buildUpgradeUrl, getUpgradePromptDefinition } from '../config/upgradeExperience';
import { trackUpgradeClick } from '../lib/upgradeAnalytics';
import { isAnalyticsOptedOut, setAnalyticsOptOut } from '../lib/analytics';
import { getUserDisplayName } from '../lib/userDisplayName';

/**
 * Props for the SettingsDialog component.
 *
 * @interface SettingsDialogProps
 * @property {boolean} isOpen - Whether the settings dialog is currently visible
 * @property {() => void} onClose - Callback fired when the dialog should be closed
 */
interface SettingsDialogProps {
  /** Controls the visibility of the settings dialog */
  isOpen: boolean;
  /** Callback function invoked when the dialog needs to be closed */
  onClose: () => void;
  /** Tab to open when dialog becomes visible (consumed only on open transition) */
  defaultTab?: SettingsTab;
}

/**
 * Union type representing the available settings tabs.
 *
 * - `'profile'` - User profile and account settings
 * - `'general'` - General application preferences (language, theme, colors)
 * - `'subscription'` - Subscription status and quota information
 * - `'agent'` - Agent API keys
 */
export type SettingsTab = 'profile' | 'general' | 'subscription' | 'agent';

const ALLOWED_SETTINGS_TABS = new Set<SettingsTab>(['profile', 'general', 'subscription', 'agent']);

export const SettingsDialog: React.FC<SettingsDialogProps> = ({ isOpen, onClose, defaultTab }) => {
  const isMobile = useIsMobile();
  const { t: tSettings } = useTranslation('settings');
  const { t: tAuth } = useTranslation('auth');
  const { i18n } = useTranslation();
  const { theme, accentColor, setTheme, setAccentColor } = useTheme();
  const { user, logout } = useAuth();
  const resolveAllowedTab = (tab: SettingsTab | string | undefined): SettingsTab =>
    tab && ALLOWED_SETTINGS_TABS.has(tab as SettingsTab) ? (tab as SettingsTab) : 'profile';
  const [selectedTab, setActiveTab] = useState<SettingsTab>(() =>
    isOpen && defaultTab ? resolveAllowedTab(defaultTab) : 'profile',
  );
  const activeTab = resolveAllowedTab(selectedTab);
  const [analyticsEnabled, setAnalyticsEnabled] = useState(() => !isAnalyticsOptedOut());
  const [wasOpen, setWasOpen] = useState(isOpen);
  const [showRedeemCodeModal, setShowRedeemCodeModal] = useState(false);
  const currentLanguage: SupportedLocale = normalizeLocale(i18n.resolvedLanguage || i18n.language);
  const settingsUpgradePrompt = getUpgradePromptDefinition('settings_subscription_upgrade');

  const handleLanguageChange = (lang: SupportedLocale) =>
    switchLocale(i18n, currentLanguage, lang);

  if (isOpen !== wasOpen) {
    setWasOpen(isOpen);
    if (isOpen && defaultTab) {
      setActiveTab(resolveAllowedTab(defaultTab));
    }
  }

  const handleLogout = () => {
    logout();
    onClose();
  };

  /**
   * Navigation items configuration for the settings sidebar.
   *
   * Each item contains:
   * - `id`: Tab identifier matching SettingsTab type
   * - `icon`: Lucide icon component
   * - `label`: Translated label text via i18n
   */
  const navItems = [
    { id: 'profile' as const, icon: User, label: tSettings('nav.profile') },
    { id: 'general' as const, icon: Settings, label: tSettings('nav.general') },
    { id: 'subscription' as const, icon: CreditCard, label: tSettings('nav.subscription', '订阅') },
    { id: 'agent' as const, icon: Key, label: tSettings('nav.agent', 'API 密钥') },
  ];

  const { containerRef: navRef, indicatorRef: navIndicatorRef } = useSlidingIndicator<HTMLElement>(
    activeTab,
    [isOpen, isMobile, navItems.length, currentLanguage],
  );

  const handleTabKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>, index: number) => {
    let nextIndex: number | null = null;
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      nextIndex = (index + 1) % navItems.length;
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
      nextIndex = (index - 1 + navItems.length) % navItems.length;
    } else if (event.key === 'Home') {
      nextIndex = 0;
    } else if (event.key === 'End') {
      nextIndex = navItems.length - 1;
    }

    if (nextIndex === null) return;
    event.preventDefault();
    const nextTab = navItems[nextIndex];
    setActiveTab(nextTab.id);
    document.getElementById(`settings-tab-${nextTab.id}`)?.focus();
  };

  return (
    <>
      {/* data-testid: modal-overlay - Modal backdrop for modal interaction tests */}
      <Modal
        open={isOpen}
        onClose={onClose}
        title={tSettings('title')}
        size="xl"
        className="h-[min(80vh,760px)]"
        bodyClassName="p-0 overflow-hidden"
        showCloseButton={true}
        closeOnBackdropClick={true}
        closeOnEscape={true}
      >
        <div className={`ui-sans-headings flex h-full min-h-0 border-t border-[hsl(var(--border-color))] ${isMobile ? 'flex-col' : ''}`}>
          {/* Left navigation */}
          <div className={`${isMobile ? 'px-3 py-2 shrink-0' : 'w-44 p-3 shrink-0'}`}>
            <nav
              ref={navRef}
              className={`group/seg relative ${isMobile ? 'flex overflow-x-auto scrollbar-none gap-1' : 'space-y-0.5'}`}
              role="tablist"
              aria-orientation={isMobile ? 'horizontal' : 'vertical'}
            >
              <span
                ref={navIndicatorRef}
                aria-hidden="true"
                data-animate="false"
                data-testid="settings-tab-indicator"
                className="pointer-events-none absolute top-0 left-0 rounded-lg bg-[hsl(var(--accent-primary)/0.15)] opacity-0 motion-segmented-indicator"
              />
              {navItems.map((item, index) => {
                const Icon = item.icon;
                const isActive = activeTab === item.id;
                return (
                  <button
                    key={item.id}
                    id={`settings-tab-${item.id}`}
                    type="button"
                    role="tab"
                    aria-selected={isActive}
                    aria-controls="settings-panel"
                    tabIndex={isActive ? 0 : -1}
                    data-segment-active={isActive ? 'true' : undefined}
                    onClick={() => setActiveTab(item.id)}
                    onKeyDown={(event) => handleTabKeyDown(event, index)}
                    data-testid={`settings-tab-${item.id}`}
                    className={`relative z-10 flex items-center transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary)/0.6)] ${
                      isMobile ? 'shrink-0 whitespace-nowrap gap-1.5 min-h-11 px-3 py-2 text-xs' : 'w-full gap-2 py-2 px-3 text-sm'
                    } rounded-lg ${
                      isActive
                        ? 'bg-[hsl(var(--accent-primary)/0.15)] group-data-[indicator-ready=true]/seg:bg-transparent text-[hsl(var(--accent-primary))] font-medium'
                        : 'text-[hsl(var(--text-secondary))] hover:bg-[hsl(var(--bg-hover))] hover:text-[hsl(var(--text-primary))]'
                    }`}
                  >
                    <Icon size={16} strokeWidth={1.5} className="shrink-0" />
                    <span>{item.label}</span>
                  </button>
                );
              })}
            </nav>
          </div>

          {/* Divider */}
          <div className={`${isMobile ? 'border-t' : 'border-l'} border-[hsl(var(--border-color))]`} />

          {/* Right content area */}
          <div
            className="flex-1 min-h-0 p-4 overflow-y-auto"
            id="settings-panel"
            role="tabpanel"
            aria-labelledby={`settings-tab-${activeTab}`}
            tabIndex={0}
          >
            <div key={activeTab} className="motion-tab-panel">
            {activeTab === 'profile' && (
              <div className="space-y-3">
                {/* User card */}
                <div className="flex items-center gap-3 p-3 rounded-xl border border-[hsl(var(--border-color))]">
                  <div className="w-12 h-12 rounded-full overflow-hidden bg-[hsl(var(--bg-tertiary))] shrink-0">
                    {user?.avatar_url ? (
                      <img src={user.avatar_url} alt="" className="w-full h-full object-cover" />
                    ) : (
                      <UserAvatar username={getUserDisplayName(user)} size={48} />
                    )}
                  </div>
                  <div className="flex-1 min-w-0">
                    <div className="font-medium text-[hsl(var(--text-primary))] truncate">
                      {getUserDisplayName(user) || tSettings('profile.anonymous')}
                    </div>
                    <div className="text-sm text-[hsl(var(--text-secondary))] truncate">
                      {user?.email}
                    </div>
                  </div>
                </div>

                {/* Logout button */}
                <Button
                  variant="secondary"
                  size={isMobile ? 'touch' : 'md'}
                  onClick={handleLogout}
                  data-testid="settings-logout-button"
                  className="w-full text-[hsl(var(--error-text))]! hover:bg-[hsl(var(--error)/0.08)]!"
                  leftIcon={<LogOut size={16} />}
                >
                  {tAuth('logout.button')}
                </Button>
              </div>
            )}

            {activeTab === 'general' && (
              <div className="space-y-5">
                {/* Language */}
                <div>
                  <div id="settings-language-label" className="text-xs font-medium text-[hsl(var(--text-secondary))] mb-2">
                    {tSettings('language.title')}
                  </div>
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-2" role="radiogroup" aria-labelledby="settings-language-label">
                    {LOCALE_LANGUAGES.map((lang) => {
                      const meta = LOCALE_METADATA[lang];
                      return (
                        <button
                          key={lang}
                          type="button"
                          role="radio"
                          aria-checked={currentLanguage === lang}
                          onClick={() => {
                            void handleLanguageChange(lang);
                          }}
                          data-testid={`language-button-${lang}`}
                          className={`p-2.5 rounded-lg border text-left text-sm transition-[border-color,background-color,transform] duration-[var(--duration-instant)] ease-[var(--ease-standard)] active:scale-[0.985] motion-reduce:active:scale-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary))] ${
                            currentLanguage === lang
                              ? 'border-[hsl(var(--accent-primary))] bg-[hsl(var(--accent-primary)/0.08)]'
                              : 'border-[hsl(var(--border-color))] hover:bg-[hsl(var(--bg-hover))]'
                          }`}
                        >
                          <div lang={meta.bcp47} dir={meta.dir} className="font-medium text-[hsl(var(--text-primary))] truncate">
                            {meta.nativeName}
                          </div>
                        </button>
                      );
                    })}
                  </div>
                </div>

                {/* Privacy: product analytics opt-out (stored per browser) */}
                <div>
                  <div className="text-xs font-medium text-[hsl(var(--text-secondary))] mb-2">
                    {tSettings('privacy.title')}
                  </div>
                  <div className="flex items-start justify-between gap-3 p-2.5 rounded-lg border border-[hsl(var(--border-color))]">
                    <div className="min-w-0">
                      <div id="settings-analytics-label" className="text-sm font-medium text-[hsl(var(--text-primary))]">
                        {tSettings('privacy.analytics')}
                      </div>
                      <p className="mt-1 text-xs text-[hsl(var(--text-secondary))]">
                        {tSettings('privacy.analyticsDescription')}{' '}
                        <a
                          href="/privacy-policy"
                          target="_blank"
                          rel="noopener noreferrer"
                          className="underline hover:text-[hsl(var(--text-primary))]"
                        >
                          {tSettings('privacy.privacyLink')}
                        </a>
                      </p>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={analyticsEnabled}
                      aria-labelledby="settings-analytics-label"
                      data-testid="analytics-toggle"
                      onClick={() => {
                        const nextEnabled = !analyticsEnabled;
                        setAnalyticsOptOut(!nextEnabled);
                        setAnalyticsEnabled(nextEnabled);
                      }}
                      className="min-h-11 min-w-11 sm:min-h-0 sm:min-w-0 inline-flex items-center justify-center p-2 -m-2 sm:p-0 sm:m-0 shrink-0 rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary))]"
                    >
                      <span
                        className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors duration-[var(--duration-fast)] ease-[var(--ease-standard)] ${
                          analyticsEnabled
                            ? 'bg-[hsl(var(--accent-primary))]'
                            : 'bg-[hsl(var(--bg-tertiary))] border border-[hsl(var(--border-color))]'
                        }`}
                      >
                        <span
                          className={`inline-block h-4 w-4 rounded-full bg-white shadow motion-switch-thumb ${
                            analyticsEnabled ? 'translate-x-4' : 'translate-x-0.5'
                          }`}
                        />
                      </span>
                    </button>
                  </div>
                </div>

                {/* Theme */}
                <div>
                  <div id="settings-theme-label" className="text-xs font-medium text-[hsl(var(--text-secondary))] mb-2">
                    {tSettings('theme.mode')}
                  </div>
                  <div className="grid grid-cols-2 gap-2" role="radiogroup" aria-labelledby="settings-theme-label">
                    {[
                      { id: 'dark', icon: Moon, label: tSettings('theme.dark') },
                      { id: 'light', icon: Sun, label: tSettings('theme.light') },
                    ].map((item) => (
                      <button
                        key={item.id}
                        type="button"
                        role="radio"
                        aria-checked={theme === item.id}
                        onClick={() => setTheme(item.id as 'dark' | 'light')}
                        data-testid={`theme-button-${item.id}`}
                        className={`p-2.5 rounded-lg border text-center text-sm transition-[border-color,background-color,transform] duration-[var(--duration-instant)] ease-[var(--ease-standard)] active:scale-[0.985] motion-reduce:active:scale-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary))] ${
                          theme === item.id
                            ? 'border-[hsl(var(--accent-primary))] bg-[hsl(var(--accent-primary)/0.08)]'
                            : 'border-[hsl(var(--border-color))] hover:bg-[hsl(var(--bg-hover))]'
                        }`}
                      >
                        <item.icon
                          key={theme === item.id ? `${item.id}-active` : item.id}
                          className={`w-4 h-4 mx-auto mb-1 ${theme === item.id ? 'motion-icon-pop' : ''}`}
                        />
                        <div className="text-[hsl(var(--text-primary))]">{item.label}</div>
                      </button>
                    ))}
                  </div>
                </div>

                {/* Accent color */}
                <div>
                  <div id="settings-accent-label" className="text-xs font-medium text-[hsl(var(--text-secondary))] mb-2">
                    {tSettings('theme.color')}
                  </div>
                  <div className="flex flex-wrap gap-1 sm:gap-2" role="radiogroup" aria-labelledby="settings-accent-label">
                    {[
                      { value: '#4a9eff', name: tSettings('theme.colors.blue', '蓝色') },
                      { value: '#22c55e', name: tSettings('theme.colors.green', '绿色') },
                      { value: '#fbbf24', name: tSettings('theme.colors.yellow', '黄色') },
                      { value: '#f87171', name: tSettings('theme.colors.red', '红色') },
                      { value: '#ec4899', name: tSettings('theme.colors.pink', '粉色') },
                      { value: '#8b5cf6', name: tSettings('theme.colors.purple', '紫色') },
                    ].map(({ value: color, name }) => (
                      <button
                        key={color}
                        type="button"
                        role="radio"
                        aria-label={name}
                        aria-checked={accentColor === color}
                        onClick={() => setAccentColor(color)}
                        data-testid="accent-color-button"
                        data-color={color}
                        className="group min-h-11 min-w-11 sm:min-h-0 sm:min-w-0 p-2 sm:p-0 inline-flex items-center justify-center rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary))]"
                      >
                        <span
                          className={`w-7 h-7 rounded-full transition-transform duration-[var(--duration-instant)] ease-[var(--ease-spring-snappy)] group-hover:scale-110 group-active:scale-95 motion-reduce:transition-none ${
                            accentColor === color ? 'ring-2 ring-offset-2 ring-offset-[hsl(var(--bg-card))]' : ''
                          }`}
                          style={{ backgroundColor: color, '--tw-ring-color': color } as React.CSSProperties}
                        />
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {activeTab === 'subscription' && (
              <div className="space-y-4">
                <SubscriptionStatus
                  onRedeemClick={() => setShowRedeemCodeModal(true)}
                  onUpgradeClick={() => {
                    onClose();
                    trackUpgradeClick(
                      settingsUpgradePrompt.source,
                      'direct',
                      'billing',
                      'page'
                    );
                    window.location.assign(
                      buildUpgradeUrl(settingsUpgradePrompt.billingPath, settingsUpgradePrompt.source)
                    );
                  }}
                  onRenewClick={() => {
                    onClose();
                    window.location.assign('/dashboard/billing');
                  }}
                />
                <div className="mt-4">
                  <h4 className="text-xs font-medium text-[hsl(var(--text-secondary))] mb-2">
                    {tSettings('subscription.usage', '今日用量')}
                  </h4>
                  <QuotaBadge />
                </div>
              </div>
            )}

            {activeTab === 'agent' && (
              <div className="space-y-4">
                <AgentApiKeysPanel />
              </div>
            )}
            </div>
          </div>
        </div>
      </Modal>
      <RedeemCodeModal
        isOpen={showRedeemCodeModal}
        onClose={() => setShowRedeemCodeModal(false)}
        source={settingsUpgradePrompt.source}
      />
    </>
  );
};

export default SettingsDialog;
