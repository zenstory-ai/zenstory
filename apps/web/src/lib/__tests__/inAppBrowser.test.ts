import { afterEach, describe, expect, it, vi } from 'vitest'

const toastMock = vi.hoisted(() => ({ info: vi.fn(), success: vi.fn(), error: vi.fn() }))
vi.mock('../toast', () => ({ toast: toastMock }))

import { isInAppBrowser, notifyExportStarted } from '../inAppBrowser'

const ANDROID = 'Mozilla/5.0 (Linux; Android 14; Pixel 8'
const IPHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko)'

describe('isInAppBrowser', () => {
  it.each([
    [`${IPHONE} Mobile/15E148 MicroMessenger/8.0.47(0x18002f2c) NetType/WIFI Language/zh_CN`],
    [`${ANDROID}; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/122.0.0.0 Mobile Safari/537.36`],
    [`${IPHONE} Mobile/15E148 QQ/9.0.20.601 V1_IPH_SQ_9.0.20_1_APP_A`],
    [`${IPHONE} Mobile/15E148 [FBAN/FBIOS;FBAV/450.0.0.0]`],
    [`${IPHONE} Mobile/15E148 Safari Line/14.2.0`],
    // Desktop clients embed a browser too, so the hint must not assume a phone.
    ['Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/107.0.0.0 Safari/537.36 MicroMessenger/7.0.20.1781(0x6700143B) NetType/WIFI WindowsWechat'],
  ])('recognizes a browser embedded in another app: %s', (userAgent) => {
    expect(isInAppBrowser(userAgent)).toBe(true)
  })

  it.each([
    [`${IPHONE} Version/17.4 Mobile/15E148 Safari/604.1`],
    [`${IPHONE} CriOS/122.0.6261.89 Mobile/15E148 Safari/604.1`],
    [`${ANDROID}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Mobile Safari/537.36`],
    [`${ANDROID}) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/109.0 MQQBrowser/14.9 Mobile Safari/537.36`],
    ['Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36'],
  ])('leaves a standalone browser alone: %s', (userAgent) => {
    expect(isInAppBrowser(userAgent)).toBe(false)
  })
})

describe('notifyExportStarted', () => {
  const t = (key: string) => key

  afterEach(() => {
    vi.restoreAllMocks()
    vi.clearAllMocks()
  })

  it('reports success as before in a standalone browser, and nothing without a message', () => {
    notifyExportStarted(t, 'exported')
    notifyExportStarted(t)
    expect(toastMock.success.mock.calls).toEqual([['exported']])
    expect(toastMock.info).not.toHaveBeenCalled()
  })

  it('gives the way out instead of a success claim inside another app', () => {
    vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue(`${IPHONE} Mobile/15E148 MicroMessenger/8.0.47`)
    notifyExportStarted(t, 'exported')
    expect(toastMock.success).not.toHaveBeenCalled()
    expect(toastMock.info).toHaveBeenCalledWith('common:exportInAppBrowserHint', { long: true })
  })
})
