import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { LanguageSwitcher } from '../LanguageSwitcher'

const changeLanguage = vi.fn()
let currentLanguage = 'zh'

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    i18n: {
      language: currentLanguage,
      resolvedLanguage: currentLanguage,
      changeLanguage,
    },
    t: (key: string, opts?: { defaultValue?: string }) =>
      (
        {
          'common:language.select': 'Select language',
        } as Record<string, string>
      )[key] ??
      opts?.defaultValue ??
      key,
  }),
}))

describe('LanguageSwitcher', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    currentLanguage = 'zh'
  })

  it('opens the language menu in icon mode and selects another language', () => {
    render(<LanguageSwitcher />)

    const trigger = screen.getByTestId('language-switcher-trigger')
    expect(trigger).toHaveAttribute('title', 'Select language')
    expect(trigger).toHaveAccessibleName('简体中文 · Select language')

    fireEvent.click(trigger)
    expect(screen.getByTestId('language-switcher-menu')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('language-option-id'))
    expect(changeLanguage).toHaveBeenCalledWith('id')
  })

  it('renders the full variant with native endonym and switches to zh-TW', () => {
    currentLanguage = 'en'
    render(<LanguageSwitcher variant="full" />)

    const trigger = screen.getByRole('button', { name: /English/i })
    fireEvent.click(trigger)
    fireEvent.click(screen.getByTestId('language-option-zh-TW'))

    expect(changeLanguage).toHaveBeenCalledWith('zh-TW')
  })
})
