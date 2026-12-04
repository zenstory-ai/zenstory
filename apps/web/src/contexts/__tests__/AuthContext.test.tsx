import { renderHook, act, waitFor, render, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { ReactNode, StrictMode } from 'react'
import i18next from 'i18next'
import { AuthIdentityQueryBoundary, AuthProvider, useAuth, User } from '../AuthContext'
import * as api from '@/lib/api'
import { trackEvent } from '@/lib/analytics'
import { getPreferredProjectType, setPreferredProjectType } from '@/lib/preferredProjectType'

vi.mock('@/lib/api', () => ({
  authApi: { login: vi.fn(), register: vi.fn(), verifyEmail: vi.fn(), resendVerification: vi.fn() },
}))

vi.mock('@/lib/analytics', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/analytics')>()),
  trackEvent: vi.fn(),
}))

const mockFetch = vi.fn()
global.fetch = mockFetch
vi.spyOn(console, 'log').mockImplementation(() => {})
vi.spyOn(console, 'warn').mockImplementation(() => {})
vi.spyOn(console, 'error').mockImplementation(() => {})

const wrapper = ({ children }: { children: ReactNode }) => <AuthProvider>{children}</AuthProvider>
const okJson = (body: unknown) => ({ ok: true, status: 200, json: () => Promise.resolve(body) })

const createMockUser = (overrides?: Partial<User>): User => ({
  id: 'user-123', username: 'testuser', email: 'test@example.com', email_verified: true,
  avatar_url: undefined, nickname: undefined, is_active: true, is_superuser: false,
  created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-01T00:00:00Z',
  ...overrides,
})

const createMockAuthResponse = (user?: Partial<User>) => ({
  access_token: 'mock-access-token', refresh_token: 'mock-refresh-token', user: createMockUser(user),
})

const seedTokens = (opts: { access?: string; refresh?: string; user?: unknown; validatedAt?: string } = {}) => {
  if (opts.access !== undefined) localStorage.setItem('access_token', opts.access)
  if (opts.refresh !== undefined) localStorage.setItem('refresh_token', opts.refresh)
  if (opts.user !== undefined) localStorage.setItem('user', typeof opts.user === 'string' ? opts.user : JSON.stringify(opts.user))
  if (opts.validatedAt !== undefined) localStorage.setItem('auth_validated_at', opts.validatedAt)
}

async function mountAuth() {
  const rendered = renderHook(() => useAuth(), { wrapper })
  await waitFor(() => expect(rendered.result.current.loading).toBe(false))
  return rendered
}

async function withI18nLanguage(lang: string, fn: () => Promise<void>) {
  const prev = i18next.language
  Object.defineProperty(i18next, 'language', { value: lang, configurable: true })
  try { await fn() } finally { Object.defineProperty(i18next, 'language', { value: prev, configurable: true }) }
}

function setLocation(overrides: Record<string, unknown> = {}) {
  Object.defineProperty(window, 'location', {
    value: { href: '', search: '', origin: 'http://localhost:5173', pathname: '/', ...overrides },
    writable: true,
  })
}

describe('AuthContext', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockFetch.mockReset()
    localStorage.clear()
    sessionStorage.clear()
    setLocation()
  })

  afterEach(() => {
    vi.clearAllTimers()
  })

  describe('initialization & cache TTL', () => {
    it.each([
      { label: 'no tokens', setup: () => {} },
      { label: 'empty string tokens', setup: () => seedTokens({ access: '', refresh: '' }) },
    ])('starts unauthenticated with $label', async ({ setup }) => {
      setup()
      const { result } = await mountAuth()
      expect(result.current.user).toBeNull()
      expect(result.current.loading).toBe(false)
    })

    it('initializes with user from localStorage when tokens exist and valid', async () => {
      const mockUser = createMockUser()
      seedTokens({ access: 'valid-token', refresh: 'valid-refresh-token', user: mockUser })
      mockFetch.mockResolvedValueOnce(okJson(mockUser))

      const { result } = await mountAuth()
      expect(result.current.user).toEqual(mockUser)
      expect(mockFetch).toHaveBeenCalledWith(
        expect.stringContaining('/api/auth/me'),
        expect.objectContaining({ headers: expect.objectContaining({ Authorization: 'Bearer valid-token' }) }),
      )
    })

    it('refreshes tokens when /api/auth/me returns 401 and refresh succeeds', async () => {
      const mockUser = createMockUser()
      seedTokens({ access: 'invalid-token', refresh: 'valid-refresh-token' })
      mockFetch
        .mockResolvedValueOnce({ ok: false, status: 401 })
        .mockResolvedValueOnce(okJson({ access_token: 'new-access-token', refresh_token: 'new-refresh-token', user: mockUser }))

      const { result } = await mountAuth()
      expect(result.current.user).toEqual(mockUser)
      expect(localStorage.getItem('access_token')).toBe('new-access-token')
      expect(localStorage.getItem('refresh_token')).toBe('new-refresh-token')
    })

    it('clears auth state when both /me and refresh return 401', async () => {
      seedTokens({ access: 'invalid-token', refresh: 'invalid-refresh-token', user: createMockUser() })
      mockFetch.mockResolvedValueOnce({ ok: false, status: 401 }).mockResolvedValueOnce({ ok: false, status: 401 })

      const { result } = await mountAuth()
      expect(result.current.user).toBeNull()
      expect(localStorage.getItem('access_token')).toBeNull()
      expect(localStorage.getItem('refresh_token')).toBeNull()
    })

    it('preserves tokens on transient network error or retryable 503 during init', async () => {
      seedTokens({ access: 'some-token' })
      mockFetch.mockRejectedValueOnce(new Error('Network error'))
      let mounted = await mountAuth()
      expect(mounted.result.current.user).toBeNull()
      expect(localStorage.getItem('access_token')).toBe('some-token')
      mounted.unmount()

      seedTokens({ access: 'expired-access', refresh: 'valid-refresh' })
      mockFetch.mockResolvedValueOnce({ ok: false, status: 401 }).mockResolvedValueOnce({ ok: false, status: 503 })
      mounted = await mountAuth()
      expect(mounted.result.current.user).toBeNull()
      expect(localStorage.getItem('access_token')).toBe('expired-access')
      expect(localStorage.getItem('refresh_token')).toBe('valid-refresh')
    })

    it('uses cached user immediately within TTL and triggers background validation', async () => {
      const mockUser = createMockUser()
      seedTokens({ access: 'valid-token', refresh: 'valid-refresh-token', user: mockUser, validatedAt: Date.now().toString() })
      mockFetch.mockResolvedValueOnce(okJson(mockUser))

      const { result } = renderHook(() => useAuth(), { wrapper })
      await waitFor(() => expect(result.current.user).toEqual(mockUser))
      await waitFor(() => expect(mockFetch).toHaveBeenCalledWith(
        expect.stringContaining('/api/auth/me'),
        expect.objectContaining({ headers: expect.objectContaining({ Authorization: 'Bearer valid-token' }) }),
      ))
    })

    it.each([
      { label: 'expired TTL', user: createMockUser(), validatedAt: String(Date.now() - 5 * 60 * 1000 - 1000) },
      { label: 'corrupted auth_validated_at', user: createMockUser(), validatedAt: 'not-a-number' },
      { label: 'corrupted user JSON', user: 'not-valid-json', validatedAt: Date.now().toString() },
    ])('falls back to server validation on $label', async ({ user, validatedAt }) => {
      const expectedUser = createMockUser()
      seedTokens({ access: 'valid-token', refresh: 'valid-refresh-token', user, validatedAt })
      mockFetch.mockResolvedValueOnce(okJson(expectedUser))

      const { result } = await mountAuth()
      expect(result.current.user).toEqual(expectedUser)
      expect(mockFetch).toHaveBeenCalledWith(expect.stringContaining('/api/auth/me'), expect.any(Object))
    })
  })

  describe('login, logout & races', () => {
    it('clears account A queries before account B mounts and ignores a late A request', async () => {
      let resolveLateA!: (value: string) => void
      let aRequestCount = 0
      const loadIdentityData = vi.fn((userId: string) => {
        if (userId === 'user-a') {
          aRequestCount += 1
          return aRequestCount === 1
            ? Promise.resolve('account-a-data')
            : new Promise<string>((resolve) => { resolveLateA = resolve })
        }
        return Promise.resolve('account-b-data')
      })
      vi.mocked(api.authApi.login).mockImplementation(async (username: string) => createMockAuthResponse({ id: username, username }))
      mockFetch.mockResolvedValue({ ok: true })
      const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })

      function Probe() {
        const auth = useAuth()
        const query = useQuery({ queryKey: ['identity-data'], enabled: Boolean(auth.user), queryFn: () => loadIdentityData(auth.user!.id) })
        return (
          <div>
            <button onClick={() => void auth.login('user-a', 'password')}>Login A</button>
            <button onClick={() => void auth.login('user-b', 'password')}>Login B</button>
            <button onClick={auth.logout}>Logout</button>
            <span>{query.data}</span>
          </div>
        )
      }

      render(
        <QueryClientProvider client={queryClient}>
          <AuthProvider><AuthIdentityQueryBoundary><Probe /></AuthIdentityQueryBoundary></AuthProvider>
        </QueryClientProvider>,
      )
      await screen.findByRole('button', { name: 'Login A' })
      fireEvent.click(screen.getByRole('button', { name: 'Login A' }))
      expect(await screen.findByText('account-a-data')).toBeInTheDocument()

      void queryClient.invalidateQueries({ queryKey: ['identity-data'] })
      await waitFor(() => expect(loadIdentityData).toHaveBeenCalledTimes(2))
      fireEvent.click(screen.getByRole('button', { name: 'Logout' }))
      await waitFor(() => expect(screen.queryByText('account-a-data')).not.toBeInTheDocument())
      fireEvent.click(screen.getByRole('button', { name: 'Login B' }))
      expect(await screen.findByText('account-b-data')).toBeInTheDocument()

      resolveLateA('late-account-a-data')
      await act(async () => Promise.resolve())

      expect(screen.getByText('account-b-data')).toBeInTheDocument()
      expect(screen.queryByText('late-account-a-data')).not.toBeInTheDocument()
      expect(queryClient.getQueryData(['identity-data'])).toBe('account-b-data')
      expect(loadIdentityData.mock.calls.filter(([id]) => id === 'user-b')).toHaveLength(1)
    })

    it('does not let a rejected stale init request clear a newer login', async () => {
      seedTokens({ access: 'old-access', refresh: 'old-refresh' })
      let rejectInit!: (error: Error) => void
      mockFetch.mockReturnValueOnce(new Promise((_resolve, reject) => { rejectInit = reject }))
      const newResponse = createMockAuthResponse({ id: 'new-user' })
      vi.mocked(api.authApi.login).mockResolvedValueOnce(newResponse)
      const { result } = renderHook(() => useAuth(), { wrapper })

      await act(async () => result.current.login('new-user', 'password'))
      rejectInit(new Error('old request failed'))

      await waitFor(() => expect(result.current.loading).toBe(false))
      expect(result.current.user).toEqual(newResponse.user)
      expect(localStorage.getItem('access_token')).toBe(newResponse.access_token)
    })

    it('persists tokens, user, and auth_validated_at across rerenders and clears all on logout/auth:logout', async () => {
      const mockResponse = createMockAuthResponse({ username: 'newuser' })
      vi.mocked(api.authApi.login).mockResolvedValueOnce(mockResponse)
      localStorage.setItem(
        'zenstory_upgrade_funnel_pending_events',
        JSON.stringify([{ event_name: 'upgrade_entry_click', action: 'click', source: 's', surface: 'modal', occurred_at: '2026-10-05T00:00:00Z' }]),
      )

      const { result, rerender } = await mountAuth()
      await act(async () => { await result.current.login('newuser', 'password123') })

      expect(api.authApi.login).toHaveBeenCalledWith('newuser', 'password123')
      expect(result.current.user).toEqual(mockResponse.user)
      expect(localStorage.getItem('access_token')).toBe(mockResponse.access_token)
      expect(localStorage.getItem('refresh_token')).toBe(mockResponse.refresh_token)
      expect(JSON.parse(localStorage.getItem('user') || '{}').username).toBe('newuser')
      expect(parseInt(localStorage.getItem('auth_validated_at')!, 10)).toBeGreaterThan(Date.now() - 1000)

      rerender()
      expect(result.current.user).toEqual(mockResponse.user)

      // Idempotent logout clears tokens, user, validatedAt, and queued funnel events.
      act(() => { result.current.logout(); result.current.logout() })
      expect(result.current.user).toBeNull()
      expect(localStorage.getItem('access_token')).toBeNull()
      expect(localStorage.getItem('refresh_token')).toBeNull()
      expect(localStorage.getItem('user')).toBeNull()
      expect(localStorage.getItem('auth_validated_at')).toBeNull()
      expect(localStorage.getItem('zenstory_upgrade_funnel_pending_events')).toBeNull()

      // auth:logout event also clears state.
      vi.mocked(api.authApi.login).mockResolvedValueOnce(mockResponse)
      await act(async () => { await result.current.login('newuser', 'password123') })
      act(() => { window.dispatchEvent(new CustomEvent('auth:logout')) })
      expect(result.current.user).toBeNull()
    })

    it('sends best-effort server logout with captured token and blocks late background validation from resurrecting/overwriting', async () => {
      const oldUser = createMockUser({ id: 'old-user', username: 'old-user' })
      seedTokens({ access: 'captured-access', refresh: 'captured-refresh', user: oldUser, validatedAt: Date.now().toString() })
      let resolveValidation!: (response: unknown) => void
      mockFetch
        .mockReturnValueOnce(new Promise((resolve) => { resolveValidation = resolve }))
        .mockRejectedValueOnce(new Error('offline'))

      const { result, unmount } = renderHook(() => useAuth(), { wrapper })
      await waitFor(() => expect(result.current.user).toEqual(oldUser))

      act(() => result.current.logout())
      expect(result.current.user).toBeNull()
      expect(localStorage.getItem('access_token')).toBeNull()
      expect(mockFetch).toHaveBeenCalledWith(
        expect.stringContaining('/api/auth/logout'),
        expect.objectContaining({ method: 'POST', headers: { Authorization: 'Bearer captured-access' } }),
      )

      resolveValidation(okJson(oldUser))
      await waitFor(() => expect(result.current.user).toBeNull())
      expect(localStorage.getItem('user')).toBeNull()
      unmount()

      // Late background validation also cannot overwrite a newer login.
      const newResponse = createMockAuthResponse({ id: 'new-user', username: 'new-user' })
      seedTokens({ access: 'old-access', refresh: 'old-refresh', user: oldUser, validatedAt: Date.now().toString() })
      mockFetch.mockReturnValueOnce(new Promise((resolve) => { resolveValidation = resolve }))
      vi.mocked(api.authApi.login).mockResolvedValueOnce(newResponse)
      const second = renderHook(() => useAuth(), { wrapper })
      await waitFor(() => expect(second.result.current.user).toEqual(oldUser))

      await act(async () => second.result.current.login('new-user', 'password'))
      resolveValidation(okJson(oldUser))
      await waitFor(() => expect(second.result.current.user).toEqual(newResponse.user))
      expect(localStorage.getItem('access_token')).toBe(newResponse.access_token)
      expect(JSON.parse(localStorage.getItem('user') || '{}').id).toBe('new-user')
    })
  })

  describe('register, verifyEmail, resendVerification & error handling', () => {
    it('registers with visitor language + entry source without authenticating', async () => {
      localStorage.setItem('zenstory-language', 'en')
      sessionStorage.setItem('zenstory:entry-source', 'org_home_closing')
      const mockResponse = { email: 'new@example.com', email_verified: false }
      vi.mocked(api.authApi.register).mockResolvedValueOnce(mockResponse)

      const { result } = await mountAuth()
      let registerResult: unknown
      await act(async () => { registerResult = await result.current.register('new@example.com', 'password123') })

      expect(api.authApi.register).toHaveBeenCalledWith({ email: 'new@example.com', password: 'password123', language: 'en' })
      expect(trackEvent).toHaveBeenCalledWith('register_success', expect.objectContaining({ entry_source: 'org_home_closing' }))
      expect(registerResult).toEqual(mockResponse)
      expect(result.current.user).toBeNull()
      expect(localStorage.getItem('access_token')).toBeNull()
    })

    it('verifyEmail authenticates user, migrates preferredProjectType, and saves auth_validated_at; resendVerification forwards email', async () => {
      const mockResponse = createMockAuthResponse()
      vi.mocked(api.authApi.verifyEmail).mockResolvedValueOnce(mockResponse)
      vi.mocked(api.authApi.resendVerification).mockResolvedValueOnce({ success: true })

      const { result } = await mountAuth()
      setPreferredProjectType('short')
      await act(async () => { await result.current.verifyEmail('test@example.com', '123456') })
      expect(api.authApi.verifyEmail).toHaveBeenCalledWith('test@example.com', '123456')
      expect(result.current.user).toEqual(mockResponse.user)
      expect(localStorage.getItem('access_token')).toBe(mockResponse.access_token)
      expect(localStorage.getItem('auth_validated_at')).not.toBeNull()
      expect(getPreferredProjectType(mockResponse.user.id)).toBe('short')
      expect(getPreferredProjectType()).toBeNull()

      await act(async () => { await result.current.resendVerification('test@example.com') })
      expect(api.authApi.resendVerification).toHaveBeenCalledWith('test@example.com')
    })

    it.each([
      { name: 'login', setup: () => vi.mocked(api.authApi.login).mockRejectedValueOnce(new Error('Invalid credentials')), invoke: (a: ReturnType<typeof useAuth>) => a.login('u', 'p'), err: 'Invalid credentials' },
      { name: 'register', setup: () => vi.mocked(api.authApi.register).mockRejectedValueOnce(new Error('Email already exists')), invoke: (a: ReturnType<typeof useAuth>) => a.register('e@x.com', 'p'), err: 'Email already exists' },
      { name: 'verifyEmail', setup: () => vi.mocked(api.authApi.verifyEmail).mockRejectedValueOnce(new Error('Invalid code')), invoke: (a: ReturnType<typeof useAuth>) => a.verifyEmail('e@x.com', 'bad'), err: 'Invalid code' },
    ])('propagates $name errors cleanly with user=null', async ({ setup, invoke, err }) => {
      setup()
      const { result } = await mountAuth()
      await expect(act(async () => { await invoke(result.current) })).rejects.toThrow(err)
      expect(result.current.user).toBeNull()
      expect(result.current.loading).toBe(false)
    })
  })

  describe('OAuth callback & googleLogin', () => {
    it('tracks register_success only for new users and transfers preferredProjectType', async () => {
      const mockUser = createMockUser()
      mockFetch.mockResolvedValue(okJson(mockUser))
      vi.mocked(trackEvent).mockClear()

      const { result } = await mountAuth()
      setPreferredProjectType('screenplay')
      await act(async () => { await result.current.handleOAuthCallback('new-access', 'new-refresh', { isNewUser: true }) })
      expect(trackEvent).toHaveBeenCalledWith('register_success', expect.objectContaining({ method: 'google' }))
      expect(trackEvent).toHaveBeenCalledWith('oauth_callback_success', { is_new_user: true })
      expect(result.current.user).toEqual(mockUser)
      expect(localStorage.getItem('access_token')).toBe('new-access')
      expect(localStorage.getItem('refresh_token')).toBe('new-refresh')
      expect(getPreferredProjectType(mockUser.id)).toBe('screenplay')
      expect(getPreferredProjectType()).toBeNull()

      vi.mocked(trackEvent).mockClear()
      await act(async () => { await result.current.handleOAuthCallback('old-access', 'old-refresh') })
      expect(trackEvent).not.toHaveBeenCalledWith('register_success', expect.anything())
      expect(trackEvent).toHaveBeenCalledWith('oauth_callback_success', { is_new_user: false })
    })

    it('uses HTTPS API base on HTTPS pages and clears user on OAuth callback failure', async () => {
      setLocation({ origin: 'https://zenstory.ai', protocol: 'https:' })
      const mockUser = createMockUser()
      mockFetch.mockResolvedValueOnce(okJson(mockUser))

      const { result, unmount } = await mountAuth()
      await act(async () => { await result.current.handleOAuthCallback('oauth-access-token', 'oauth-refresh-token') })
      expect(mockFetch).toHaveBeenCalledWith(
        'https://localhost:8000/api/auth/me',
        expect.objectContaining({ headers: expect.objectContaining({ Authorization: 'Bearer oauth-access-token' }) }),
      )
      expect(result.current.user).toEqual(mockUser)
      unmount()

      localStorage.clear()
      const fresh = await mountAuth()
      mockFetch.mockResolvedValueOnce({ ok: false, status: 401 })
      await expect(act(async () => { await fresh.result.current.handleOAuthCallback('bad', 'bad') })).rejects.toThrow('Failed to fetch user info')
      expect(fresh.result.current.user).toBeNull()
    })

    it('googleLogin stores planIntent, forwards redirect, upgrades to HTTPS, and sends normalized lang', async () => {
      const { result } = await mountAuth()
      act(() => result.current.googleLogin({ planIntent: 'pro' }))
      expect(window.location.href).toContain('/api/auth/google')
      expect(sessionStorage.getItem('oauth_plan_intent')).toBe('pro')

      setLocation({ search: '?redirect=http://example.com/callback' })
      act(() => result.current.googleLogin())
      expect(window.location.href).toContain('redirect=http%3A%2F%2Fexample.com%2Fcallback')

      setLocation({ origin: 'https://zenstory.ai', protocol: 'https:' })
      act(() => result.current.googleLogin())
      expect(window.location.href).toMatch(/^https:\/\/localhost:8000\/api\/auth\/google/)

      await withI18nLanguage('en-US', async () => {
        setLocation()
        act(() => result.current.googleLogin())
        const redirected = new URL(window.location.href)
        expect(redirected.pathname).toBe('/api/auth/google')
        expect(redirected.searchParams.get('lang')).toBe('en')
      })
    })
  })

  describe('useAuth hook contract', () => {
    it('throws outside AuthProvider and exposes all context methods inside', async () => {
      expect(() => renderHook(() => useAuth())).toThrow('useAuth must be used within an AuthProvider')
      const { result } = await mountAuth()
      for (const key of ['user', 'loading', 'login', 'register', 'logout', 'handleOAuthCallback', 'verifyEmail', 'resendVerification', 'googleLogin'] as const) {
        expect(result.current).toHaveProperty(key)
      }
      expect(typeof result.current.login).toBe('function')
      expect(typeof result.current.register).toBe('function')
      expect(typeof result.current.logout).toBe('function')
    })
  })

  describe('account ui_language backfill deduplication', () => {
    it('sends PUT /api/auth/me/preferences exactly once under StrictMode and racing background /api/auth/me', async () => {
      await withI18nLanguage('en-US', async () => {
        const cachedUser = createMockUser({ id: 'backfill-user-1', ui_language: null })
        seedTokens({ access: 'valid-token', refresh: 'valid-refresh', user: cachedUser, validatedAt: String(Date.now()) })

        let resolveMe!: (value: unknown) => void
        const mePromise = new Promise((resolve) => { resolveMe = resolve })
        const preferencePuts: Array<{ body: string | null }> = []

        mockFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input)
          if (url.endsWith('/api/auth/me')) return mePromise
          if (url.endsWith('/api/auth/me/preferences') && init?.method === 'PUT') {
            preferencePuts.push({ body: typeof init.body === 'string' ? init.body : null })
            return okJson({ ui_language: 'en' })
          }
          return okJson({})
        })

        const strictWrapper = ({ children }: { children: ReactNode }) => <StrictMode><AuthProvider>{children}</AuthProvider></StrictMode>
        const { result, rerender } = renderHook(() => useAuth(), { wrapper: strictWrapper })

        await waitFor(() => expect(preferencePuts).toHaveLength(1))
        expect(JSON.parse(preferencePuts[0].body ?? '{}')).toEqual({ ui_language: 'en', only_if_unset: true })
        expect(result.current.user?.ui_language).toBe('en')
        expect(JSON.parse(localStorage.getItem('user') ?? '{}').ui_language).toBe('en')

        await act(async () => {
          resolveMe(okJson(createMockUser({ id: 'backfill-user-1', ui_language: null })))
          await Promise.resolve()
        })
        rerender()
        await new Promise((resolve) => setTimeout(resolve, 20))

        expect(preferencePuts).toHaveLength(1)
        expect(result.current.user?.ui_language).toBe('en')
        expect(JSON.parse(localStorage.getItem('user') ?? '{}').ui_language).toBe('en')
      })
    })

    it('sends zero preference PUTs when ui_language is set, backfills once per null account, and adopts server-stored value', async () => {
      await withI18nLanguage('en', async () => {
        const changeLanguageSpy = vi.spyOn(i18next, 'changeLanguage').mockResolvedValue(i18next.t)
        let serverPrefLang = 'en'
        const preferencePuts: Array<{ body: string | null }> = []
        mockFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
          if (String(input).endsWith('/api/auth/me/preferences') && init?.method === 'PUT') {
            preferencePuts.push({ body: typeof init.body === 'string' ? init.body : null })
            return okJson({ ui_language: serverPrefLang })
          }
          return okJson({})
        })

        try {
          vi.mocked(api.authApi.login).mockResolvedValueOnce(createMockAuthResponse({ id: 'user-saved', ui_language: 'en' }))
          const { result } = await mountAuth()
          await act(async () => { await result.current.login('saved@example.com', 'password') })
          await new Promise((resolve) => setTimeout(resolve, 20))
          expect(preferencePuts).toHaveLength(0)

          act(() => result.current.logout())
          vi.mocked(api.authApi.login).mockResolvedValueOnce(createMockAuthResponse({ id: 'user-null-b', ui_language: null }))
          await act(async () => { await result.current.login('nullb@example.com', 'password') })
          await waitFor(() => expect(preferencePuts).toHaveLength(1))
          expect(JSON.parse(preferencePuts[0].body ?? '{}')).toEqual({ ui_language: 'en', only_if_unset: true })

          act(() => result.current.logout())
          serverPrefLang = 'zh'
          vi.mocked(api.authApi.login).mockResolvedValueOnce(createMockAuthResponse({ id: 'user-transient-null', ui_language: null }))
          await act(async () => { await result.current.login('transient@example.com', 'password') })
          await waitFor(() => expect(result.current.user?.ui_language).toBe('zh'))
          expect(preferencePuts).toHaveLength(2)
          expect(changeLanguageSpy).toHaveBeenCalledWith('zh')
          expect(JSON.parse(localStorage.getItem('user') ?? '{}').ui_language).toBe('zh')
        } finally {
          changeLanguageSpy.mockRestore()
        }
      })
    })
  })
})
