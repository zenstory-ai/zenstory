import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { vi } from 'vitest'

const interpolate = (template: string, params?: Record<string, unknown>) =>
  params
    ? template.replace(/\{\{(\w+)\}\}/g, (_, k: string) => (k in params ? String(params[k]) : `{{${k}}}`))
    : template

export const translateWithFallback = (
  key: string,
  fallbackOrOptions?: string | Record<string, unknown>,
  maybeOptions?: Record<string, unknown>,
) => {
  if (typeof fallbackOrOptions === 'string') return interpolate(fallbackOrOptions, maybeOptions)
  if (fallbackOrOptions && typeof fallbackOrOptions === 'object') {
    const template = typeof fallbackOrOptions.defaultValue === 'string' ? fallbackOrOptions.defaultValue : key
    return interpolate(template, fallbackOrOptions)
  }
  return key
}

export const i18nKeyMock = {
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: 'zh', changeLanguage: vi.fn() },
  }),
  Trans: ({ children }: { children?: ReactNode }) => children ?? null,
}

export const i18nFallbackMock = {
  useTranslation: () => ({
    t: translateWithFallback,
    i18n: { language: 'zh', changeLanguage: vi.fn() },
  }),
  Trans: ({ children }: { children?: ReactNode }) => children ?? null,
}

export const createAuthValue = (overrides: Record<string, unknown> = {}) => ({
  user: null,
  loading: false,
  login: vi.fn(),
  register: vi.fn(),
  logout: vi.fn(),
  handleOAuthCallback: vi.fn(),
  verifyEmail: vi.fn(),
  resendVerification: vi.fn(),
  googleLogin: vi.fn(),
  ...overrides,
})

export function createQueryWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  const Wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client: queryClient }, children)
  return { queryClient, Wrapper }
}
