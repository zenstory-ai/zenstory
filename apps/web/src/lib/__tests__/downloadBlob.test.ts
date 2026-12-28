import { describe, expect, it, vi, afterEach, beforeEach } from 'vitest'
import { downloadBlob } from '../downloadBlob'

describe('downloadBlob', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('keeps each object URL readable after the click and releases every one later', () => {
    const createObjectURL = vi.spyOn(URL, 'createObjectURL')
      .mockReturnValueOnce('blob:first')
      .mockReturnValueOnce('blob:second')
    const revokeObjectURL = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const clicked: Array<{ href: string; download: string }> = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      clicked.push({ href: this.href, download: this.download })
    })

    const blob = new Blob(['hello'], { type: 'text/plain' })
    downloadBlob(blob, 'chapter.txt')
    downloadBlob(blob, 'chapter-2.txt')

    expect(createObjectURL).toHaveBeenCalledWith(blob)
    expect(clicked).toEqual([
      { href: 'blob:first', download: 'chapter.txt' },
      { href: 'blob:second', download: 'chapter-2.txt' },
    ])
    expect(document.querySelectorAll('a[download]')).toHaveLength(0)

    vi.advanceTimersByTime(10_000)
    expect(revokeObjectURL).not.toHaveBeenCalled()

    vi.runAllTimers()
    expect(revokeObjectURL.mock.calls).toEqual([['blob:first'], ['blob:second']])
  })
})
