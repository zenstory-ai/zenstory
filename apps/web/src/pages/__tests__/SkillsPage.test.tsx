// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import SkillsPage from '../SkillsPage'
import { ApiError } from '../../lib/apiClient'
import type { Skill, AddedSkill, PublicSkill, SkillCategory, MySkillsResponse, PublicSkillListResponse } from '../../types'

const TRANSLATIONS: Record<string, string> = {
  title: 'Skills', description: 'Manage your AI assistant skills', discoverTab: 'Discover', mySkillsTab: 'My Skills',
  create: 'Create', searchPlaceholder: 'Search skills', searchMySkillsPlaceholder: 'Search my skills',
  allCategories: 'All', noSkillsFound: 'No skills found', addToMine: 'Add', alreadyAdded: 'Added',
  addCount: 'users', expand: 'Expand', collapse: 'Collapse', userSkills: 'My Skills', addedSkills: 'Added Skills',
  noUserSkills: 'No skills yet', noUserSkillsHint: 'Save writing rules you reuse as skills',
  noAddedSkills: 'No added skills', createFirst: 'Create your first skill', discoverMore: 'Discover more',
  browsePublic: 'Browse public skills', noSearchResults: 'No results found',
  'skills:readonly': 'Read-only', 'skills:added': 'Added', 'skills:share.title': 'Share', 'skills:remove': 'Remove',
  'skills:editSkill': 'Edit Skill', 'skills:createSkill': 'Create Skill',
  'skills:deleteConfirm.title': 'Delete Skill', 'skills:deleteConfirm.message': 'Are you sure you want to delete this skill?',
  'skills:batch.deleteConfirmTitle': 'Delete Skills', 'skills:batch.deleteConfirmMessage': 'Delete 1 skills?',
  'batch.selectAll': 'Select All', 'batch.selected': '1 selected', 'batch.clearSelection': 'Clear', 'batch.delete': 'Delete',
  'skills:batch.selectAll': 'Select All', 'skills:batch.selected': '1 selected', 'skills:batch.clearSelection': 'Clear', 'skills:batch.delete': 'Delete',
  'skills:import.button': 'Import', 'skills:import.hint': 'Import skill package',
  'skills:form.name': 'Name', 'skills:form.namePlaceholder': 'Skill name',
  'skills:form.description': 'Description', 'skills:form.descriptionPlaceholder': 'Brief description',
  'skills:form.triggers': 'Triggers', 'skills:form.triggersPlaceholder': 'trigger1, trigger2', 'skills:form.triggersHint': 'Comma-separated keywords',
  'skills:form.instructions': 'Instructions', 'skills:form.instructionsPlaceholder': 'Detailed instructions', 'skills:form.instructionsHint': 'Markdown supported',
  'skills:collapse': 'Collapse', 'skills:expand': 'Expand', 'skills:official': 'Official',
  'common:cancel': 'Cancel', 'common:save': 'Save', 'common:delete': 'Delete', 'common:retry': 'Retry',
  'errors.loadFailed': 'Failed to load skills. Please try again.',
}

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => TRANSLATIONS[key] || key, i18n: { changeLanguage: vi.fn() } }),
}))

const mediaState = vi.hoisted(() => ({ isMobile: false }))
vi.mock('../../hooks/useMediaQuery', () => ({ useIsMobile: () => mediaState.isMobile, useIsTablet: () => false }))
vi.mock('../../lib/api', () => ({
  skillsApi: {
    mySkills: vi.fn(), create: vi.fn(), update: vi.fn(), delete: vi.fn(), batchUpdate: vi.fn(),
    importSkill: vi.fn(), exportSkill: vi.fn(), listResources: vi.fn(), getResourceContent: vi.fn(),
    upsertResource: vi.fn(), deleteResource: vi.fn(),
  },
  publicSkillsApi: { list: vi.fn(), get: vi.fn(), getCategories: vi.fn(), add: vi.fn(), remove: vi.fn() },
}))
vi.mock('../../lib/toast', () => ({ toast: { error: vi.fn(), success: vi.fn(), info: vi.fn() } }))
vi.mock('react-markdown', () => ({ default: ({ children }: { children: string }) => <div>{children}</div> }))
vi.mock('../../components/skills/ShareSkillModal', () => ({
  ShareSkillModal: ({ skill }: { skill: Skill | null }) => skill ? <div data-testid="share-modal">Share: {skill.name}</div> : null,
}))
vi.mock('../../components/subscription/UpgradePromptModal', () => ({
  UpgradePromptModal: ({ open, title, paidDescription }: { open: boolean; title: string; paidDescription?: string }) =>
    open ? <div data-testid="upgrade-modal">{title}<p data-testid="upgrade-modal-paid-description">{paidDescription}</p></div> : null,
}))

vi.spyOn(console, 'error').mockImplementation(() => {})
vi.spyOn(console, 'log').mockImplementation(() => {})

import { skillsApi, publicSkillsApi } from '../../lib/api'
import { toast } from '../../lib/toast'

const mockUserSkills: Skill[] = [
  { id: 'skill-1', name: 'Writing Assistant', description: 'Helps with creative writing', triggers: ['write', 'help'], instructions: 'You are a writing assistant.', source: 'user', is_active: true, created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-02T00:00:00Z' },
  { id: 'skill-2', name: 'Character Builder', description: 'Creates character profiles', triggers: ['character', 'profile'], instructions: 'Help create detailed character profiles.', source: 'user', is_active: true, created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-03T00:00:00Z' },
]
const mockAddedSkills: AddedSkill[] = [
  { id: 'added-1', public_skill_id: 'public-1', name: 'Plot Twist Generator', description: 'Generates plot twists', instructions: 'Generate unexpected plot twists.', category: 'Writing', source: 'added', is_active: true, added_at: '2024-01-01T00:00:00Z' },
]
const mockPublicSkills: PublicSkill[] = [
  { id: 'public-1', name: 'Dialogue Expert', description: 'Expert at writing dialogue', instructions: 'Write natural dialogue.', category: 'Writing', tags: ['dialogue'], source: 'official', author_id: null, status: 'approved', add_count: 100, created_at: '2024-01-01T00:00:00Z' },
  { id: 'public-2', name: 'World Builder', description: 'Builds immersive worlds', instructions: 'Create detailed world settings.', category: 'Worldbuilding', tags: ['world'], source: 'community', author_id: 'user-1', author_name: 'Community User', status: 'approved', add_count: 50, created_at: '2024-01-01T00:00:00Z' },
]
const mockCategories: SkillCategory[] = [
  { name: 'Writing', count: 10 },
  { name: 'Worldbuilding', count: 5 },
  { name: 'Characters', count: 8 },
]

const pubPage = (skills: PublicSkill[], total = skills.length, page = 1): PublicSkillListResponse =>
  ({ skills, total, page, page_size: 20 })
const myResp = (user_skills: Skill[] = mockUserSkills, added_skills: AddedSkill[] = mockAddedSkills): MySkillsResponse =>
  ({ user_skills, added_skills, total: user_skills.length + added_skills.length })
const cardOf = (name: string) => screen.getByRole('heading', { name }).closest('.group') as HTMLElement

async function openMySkills(waitForText = 'Writing Assistant') {
  const view = render(<SkillsPage />)
  await userEvent.click(screen.getByRole('button', { name: 'My Skills', exact: true }))
  if (waitForText) await screen.findByText(waitForText)
  return view
}

describe('SkillsPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(publicSkillsApi.list).mockImplementation(async () => pubPage(mockPublicSkills))
    vi.mocked(publicSkillsApi.getCategories).mockImplementation(async () => ({ categories: mockCategories }))
    vi.mocked(skillsApi.mySkills).mockImplementation(async () => myResp())
  })

  afterEach(() => {
    vi.clearAllMocks()
    mediaState.isMobile = false
  })

  it('keeps the public skill toggle working after translated text nodes are replaced', async () => {
    render(<SkillsPage />)
    const button = (await screen.findAllByRole('button', { name: /^Expand$/ }))[0]
    const walker = document.createTreeWalker(button, NodeFilter.SHOW_TEXT)
    let label = walker.nextNode()
    while (label && label.textContent !== 'Expand') label = walker.nextNode()
    expect(label).not.toBeNull()
    const translated = document.createElement('font')
    translated.textContent = 'Translated expand'
    label!.parentNode!.replaceChild(translated, label!)

    await userEvent.click(button)
    expect(screen.getByRole('button', { name: /^Collapse$/ })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /^Collapse$/ }))
    expect(screen.getAllByRole('button', { name: /^Expand$/ })).toHaveLength(1)
  })

  describe('Mount, Initial Load, and Tab Switching', () => {
    it('mounts without TDZ errors, loads discover once on mount, lazy-loads my skills on tab switch, and unmounts cleanly', async () => {
      const { unmount } = render(<SkillsPage />)
      await screen.findByText('Dialogue Expert')
      expect(screen.getByText('Skills')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /discover/i })).toBeInTheDocument()
      expect(publicSkillsApi.list).toHaveBeenCalledTimes(1)
      expect(publicSkillsApi.getCategories).toHaveBeenCalledTimes(1)
      expect(skillsApi.mySkills).not.toHaveBeenCalled()

      await userEvent.click(screen.getByRole('button', { name: /my skills/i }))
      await waitFor(() => expect(skillsApi.mySkills).toHaveBeenCalledTimes(1))
      expect(() => unmount()).not.toThrow()
    })

    it('shows loading spinner while initial discover request is pending', () => {
      vi.mocked(publicSkillsApi.list).mockImplementation(() => new Promise(() => {}))
      render(<SkillsPage />)
      expect(document.querySelector('.animate-spin')).toBeInTheDocument()
    })

    it('ignores a stale public-skill response after a newer request resolves', async () => {
      let resolveInitial!: (value: PublicSkillListResponse) => void
      vi.mocked(publicSkillsApi.list)
        .mockImplementationOnce(() => new Promise((resolve) => { resolveInitial = resolve }))
        .mockResolvedValueOnce(pubPage([{ ...mockPublicSkills[1], name: 'Newest category result' }]))
      const user = userEvent.setup()
      render(<SkillsPage />)

      await user.type(screen.getByPlaceholderText('Search skills'), 'w')
      expect(await screen.findByText('Newest category result')).toBeInTheDocument()

      resolveInitial(pubPage([{ ...mockPublicSkills[0], name: 'Stale initial result' }]))
      await waitFor(() => expect(screen.queryByText('Stale initial result')).not.toBeInTheDocument())
      expect(screen.getByText('Newest category result')).toBeInTheDocument()
    })
  })

  describe('Discover Tab', () => {
    it('displays public skills and categories, filters by category, searches, and adds public skills', async () => {
      vi.mocked(publicSkillsApi.add).mockResolvedValue(undefined)
      render(<SkillsPage />)
      await screen.findByText('Dialogue Expert')
      expect(screen.getByText('World Builder')).toBeInTheDocument()
      expect(screen.getByText('Writing')).toBeInTheDocument()
      expect(screen.getByText('Worldbuilding')).toBeInTheDocument()

      await userEvent.click(await screen.findByRole('button', { name: 'Writing' }))
      await waitFor(() => expect(publicSkillsApi.list).toHaveBeenCalledWith(expect.objectContaining({ category: 'Writing' })))

      await userEvent.type(screen.getByPlaceholderText('Search skills'), 'dialogue')
      await waitFor(() => expect(publicSkillsApi.list).toHaveBeenCalledWith(expect.objectContaining({ search: 'dialogue' })), { timeout: 1000 })

      await userEvent.click(screen.getAllByRole('button', { name: /add$/i })[0])
      await waitFor(() => expect(publicSkillsApi.add).toHaveBeenCalled())
    })

    it('loads the next page of public skills with "load more"', async () => {
      const page2Skill = { ...mockPublicSkills[1], id: 'public-21', name: 'Twenty First Skill' }
      vi.mocked(publicSkillsApi.list)
        .mockResolvedValueOnce(pubPage(mockPublicSkills, 3, 1))
        .mockResolvedValueOnce(pubPage([page2Skill], 3, 2))
      render(<SkillsPage />)
      await screen.findByText('Dialogue Expert')

      await userEvent.click(screen.getByRole('button', { name: 'loadMore' }))
      expect(await screen.findByText('Twenty First Skill')).toBeInTheDocument()
      expect(publicSkillsApi.list).toHaveBeenLastCalledWith(expect.objectContaining({ page: 2, page_size: 20 }))
      expect(screen.getByText('Dialogue Expert')).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'loadMore' })).not.toBeInTheDocument()
    })

    it('debounces the discover search and waits for IME composition to end', async () => {
      render(<SkillsPage />)
      await screen.findByText('Dialogue Expert')
      vi.mocked(publicSkillsApi.list).mockClear()

      const search = screen.getByTestId('public-skill-search')
      fireEvent.compositionStart(search)
      fireEvent.change(search, { target: { value: 'ren' } })
      fireEvent.change(search, { target: { value: 'renwu' } })
      await new Promise((resolve) => setTimeout(resolve, 400))
      expect(publicSkillsApi.list).not.toHaveBeenCalled()

      fireEvent.change(search, { target: { value: '人物' } })
      fireEvent.compositionEnd(search, { target: { value: '人物' } })
      await waitFor(() => expect(publicSkillsApi.list).toHaveBeenCalledTimes(1))
      expect(publicSkillsApi.list).toHaveBeenCalledWith(expect.objectContaining({ search: '人物' }))

      vi.mocked(publicSkillsApi.list).mockClear()
      fireEvent.change(search, { target: { value: '人物a' } })
      fireEvent.change(search, { target: { value: '人物ab' } })
      fireEvent.change(search, { target: { value: '人物abc' } })
      await waitFor(() => expect(publicSkillsApi.list).toHaveBeenCalledTimes(1))
      expect(publicSkillsApi.list).toHaveBeenCalledWith(expect.objectContaining({ search: '人物abc' }))
    })
  })

  describe('My Skills Tab', () => {
    it('displays user/added skills, updates semantic selection state, and searches my skills', async () => {
      await openMySkills()
      expect(screen.getByText('Character Builder')).toBeInTheDocument()
      expect(screen.getByText('Plot Twist Generator')).toBeInTheDocument()

      const selectionToggle = within(cardOf('Writing Assistant')).getByTestId('skill-selection-toggle')
      expect(selectionToggle).toHaveAttribute('aria-pressed', 'false')
      await userEvent.click(selectionToggle)
      expect(selectionToggle).toHaveAttribute('aria-pressed', 'true')

      vi.mocked(skillsApi.mySkills).mockClear()
      await userEvent.type(screen.getByPlaceholderText('Search my skills'), 'writing')
      await waitFor(() => expect(skillsApi.mySkills).toHaveBeenCalledWith(expect.objectContaining({ search: 'writing' })), { timeout: 1000 })
    })

    it('opens create skill modal, keeps typing focus, and enforces field maxLength counters', async () => {
      await openMySkills()
      await userEvent.click(screen.getByRole('button', { name: /create$/i }))
      expect(await screen.findByText('Create Skill')).toBeInTheDocument()

      const nameInput = screen.getByPlaceholderText('Skill name')
      expect(nameInput).toHaveAttribute('maxLength', '100')
      expect(screen.getByPlaceholderText('Brief description')).toHaveAttribute('maxLength', '1024')
      expect(screen.getByPlaceholderText('Detailed instructions')).toHaveAttribute('maxLength', '50000')

      await userEvent.type(nameInput, 'Skill 123')
      expect(nameInput).toHaveValue('Skill 123')
      expect(nameInput).toHaveFocus()
      expect(screen.getByText('9 / 100')).toBeInTheDocument()
    })

    it('keeps the skill name row free of 44px action buttons on phones and beside title on desktop', async () => {
      mediaState.isMobile = true
      const { unmount } = await openMySkills()
      const card = cardOf('Writing Assistant')
      const titleRow = screen.getByRole('heading', { name: 'Writing Assistant' }).closest('.items-start') as HTMLElement
      const actions = within(card).getByTestId('skill-card-actions')

      expect(within(actions).getByRole('button', { name: 'Edit Skill' })).toBeInTheDocument()
      expect(titleRow.contains(actions)).toBe(false)
      expect(within(titleRow).queryByRole('button', { name: 'Edit Skill' })).toBeNull()

      const addedHeading = await screen.findByRole('heading', { name: 'Plot Twist Generator' })
      expect(within(addedHeading.closest('.items-start') as HTMLElement).queryByRole('button', { name: 'Remove' })).toBeNull()
      expect(within(addedHeading.closest('.group') as HTMLElement).getByRole('button', { name: 'Remove' })).toBeInTheDocument()
      unmount()

      mediaState.isMobile = false
      await openMySkills()
      const desktopRow = screen.getByRole('heading', { name: 'Writing Assistant' }).closest('.items-start') as HTMLElement
      expect(within(desktopRow).getByRole('button', { name: 'Edit Skill' })).toBeInTheDocument()
    })

    it('shows upgrade modal when creating skill hits quota limit', async () => {
      vi.mocked(skillsApi.create).mockRejectedValueOnce(new ApiError(402, 'ERR_QUOTA_EXCEEDED'))
      await openMySkills()
      await userEvent.click(screen.getByRole('button', { name: /create$/i }))
      await screen.findByText('Create Skill')
      await userEvent.type(screen.getByPlaceholderText('Skill name'), 'Quota Skill')
      await userEvent.type(screen.getByPlaceholderText('Detailed instructions'), 'do something')
      await userEvent.click(screen.getByRole('button', { name: /save/i }))

      await waitFor(() => {
        expect(skillsApi.create).toHaveBeenCalled()
        expect(screen.getByTestId('upgrade-modal')).toBeInTheDocument()
      })
      expect(screen.getByTestId('upgrade-modal-paid-description')).toHaveTextContent('skills:quota.createPaidDescription')
    })

    it('sends an empty description when cleared while editing and shows shared review status', async () => {
      vi.mocked(skillsApi.update).mockResolvedValueOnce(mockUserSkills[0])
      vi.mocked(skillsApi.mySkills).mockResolvedValue(myResp([{ ...mockUserSkills[0], share_status: 'unpublished' }], []))
      await openMySkills()
      expect(screen.getByTestId('skill-share-status')).toHaveTextContent('skills:shareStatus.unpublished')

      await userEvent.click(screen.getAllByRole('button', { name: 'Edit Skill' })[0])
      await userEvent.clear(screen.getByPlaceholderText('Brief description'))
      await userEvent.click(screen.getByRole('button', { name: /save/i }))
      await waitFor(() => expect(skillsApi.update).toHaveBeenCalledWith('skill-1', expect.objectContaining({ description: '' })))
    })
  })

  describe('Import, export and resources', () => {
    it('imports a skill package and shows returned warnings', async () => {
      vi.mocked(skillsApi.importSkill).mockResolvedValueOnce({
        skill: { ...mockUserSkills[0], id: 'imported-1', name: 'Imported Skill' },
        warnings: ['scripts/run.py: scripts are not supported', 'assets/logo.png: unsupported file type'],
      })
      render(<SkillsPage />)

      const file = new File(['zip-bytes'], 'my-skill.zip', { type: 'application/zip' })
      await userEvent.upload(screen.getByTestId('skill-import-input'), file)
      await waitFor(() => expect(skillsApi.importSkill).toHaveBeenCalledWith(file))

      const result = await screen.findByTestId('skill-import-result')
      expect(result).toHaveTextContent('scripts/run.py: scripts are not supported')
      expect(result).toHaveTextContent('assets/logo.png: unsupported file type')
      await waitFor(() => expect(skillsApi.mySkills).toHaveBeenCalled())
    })

    it('rejects unsupported import file types before calling the API', async () => {
      render(<SkillsPage />)
      const file = new File(['x'], 'tool.exe', { type: 'application/octet-stream' })
      await userEvent.upload(screen.getByTestId('skill-import-input'), file, { applyAccept: false })
      expect(skillsApi.importSkill).not.toHaveBeenCalled()
      expect(toast.error).toHaveBeenCalledWith('skills:import.invalidType')
    })

    it('exports a skill as zip', async () => {
      vi.mocked(skillsApi.exportSkill).mockResolvedValueOnce(undefined)
      await openMySkills()
      await userEvent.click(screen.getAllByRole('button', { name: 'skills:export.button' })[0])
      expect(skillsApi.exportSkill).toHaveBeenCalledWith('skill-1', 'Writing Assistant')
    })

    it('shows resources read-only for added skills and hides section when empty', async () => {
      vi.mocked(skillsApi.listResources).mockResolvedValueOnce({
        resources: [{ path: 'references/guide.md', size: 120, updated_at: '2024-01-01T00:00:00Z' }],
      })
      vi.mocked(skillsApi.getResourceContent).mockResolvedValue({ path: 'references/guide.md', content: '# Guide' })
      const { unmount } = await openMySkills()

      const addedCard = cardOf('Plot Twist Generator')
      await userEvent.click(within(addedCard).getByTitle('Expand'))
      const section = await within(addedCard).findByTestId('skill-resources-section')
      expect(skillsApi.listResources).toHaveBeenCalledWith('added-1')
      expect(within(section).queryByText('resources.add')).not.toBeInTheDocument()
      expect(within(section).queryByRole('button', { name: 'resources.delete' })).not.toBeInTheDocument()

      await userEvent.click(within(section).getByText('references/guide.md'))
      const textarea = await within(section).findByRole('textbox', { name: 'resources.content' })
      expect(textarea).toHaveValue('# Guide')
      expect(textarea).toHaveAttribute('readonly')
      expect(within(section).queryByText('resources.saveFile')).not.toBeInTheDocument()
      unmount()

      vi.mocked(skillsApi.listResources).mockResolvedValueOnce({ resources: [] })
      await openMySkills()
      const emptyCard = cardOf('Plot Twist Generator')
      await userEvent.click(within(emptyCard).getByTitle('Expand'))
      await waitFor(() => expect(skillsApi.listResources).toHaveBeenCalledTimes(2))
      expect(within(emptyCard).queryByTestId('skill-resources-section')).not.toBeInTheDocument()
    })

    it('validates resource path prefix and extension before saving own skill resources', async () => {
      vi.mocked(skillsApi.listResources).mockResolvedValue({ resources: [] })
      vi.mocked(skillsApi.upsertResource).mockResolvedValue({})
      await openMySkills()

      await userEvent.click(screen.getAllByRole('button', { name: 'Edit Skill' })[0])
      const section = await screen.findByTestId('skill-resources-section')
      await userEvent.click(within(section).getByText('resources.add'))
      const pathInput = within(section).getByRole('textbox', { name: 'resources.path' })
      await userEvent.type(within(section).getByRole('textbox', { name: 'resources.content' }), 'notes')

      for (const [badPath, expectedErr] of [['notes/a.md', 'resources.errors.prefix'], ['references/run.py', 'resources.errors.extension']]) {
        await userEvent.clear(pathInput)
        await userEvent.type(pathInput, badPath)
        await userEvent.click(within(section).getByText('resources.saveFile'))
        expect(within(section).getByRole('alert')).toHaveTextContent(expectedErr)
      }
      expect(skillsApi.upsertResource).not.toHaveBeenCalled()

      await userEvent.clear(pathInput)
      await userEvent.type(pathInput, 'references/notes.md')
      await userEvent.click(within(section).getByText('resources.saveFile'))
      await waitFor(() => expect(skillsApi.upsertResource).toHaveBeenCalledWith('skill-1', 'references/notes.md', 'notes'))
    })
  })

  describe('Error Handling & Empty States', () => {
    it('shows retryable errors for discover, my skills, and categories without misleading empty states', async () => {
      vi.mocked(publicSkillsApi.list).mockRejectedValueOnce(new Error('offline'))
      vi.mocked(publicSkillsApi.getCategories)
        .mockRejectedValueOnce(new Error('categories unavailable'))
        .mockResolvedValueOnce({ categories: mockCategories })
      render(<SkillsPage />)

      const listAlert = (await screen.findByText('Failed to load skills. Please try again.')).closest('[role="alert"]') as HTMLElement
      const catAlert = (await screen.findByText('skills:errors.categoriesLoadFailed')).closest('[role="alert"]') as HTMLElement
      expect(screen.queryByText('noDiscoverableSkills')).not.toBeInTheDocument()

      await userEvent.click(within(listAlert).getByRole('button', { name: 'Retry' }))
      await screen.findByText('Dialogue Expert')
      expect(publicSkillsApi.list).toHaveBeenCalledTimes(2)

      await userEvent.click(within(catAlert).getByRole('button', { name: 'Retry' }))
      await waitFor(() => expect(publicSkillsApi.getCategories).toHaveBeenCalledTimes(2))
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()

      vi.mocked(skillsApi.mySkills).mockRejectedValueOnce(new Error('offline'))
      await userEvent.click(screen.getByRole('button', { name: 'My Skills', exact: true }))
      const myAlert = await screen.findByRole('alert')
      expect(screen.queryByText('No skills yet')).not.toBeInTheDocument()
      await userEvent.click(within(myAlert).getByRole('button', { name: 'Retry' }))
      await screen.findByText('Writing Assistant')
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      expect(skillsApi.mySkills).toHaveBeenCalledTimes(2)
    })

    it('preserves the search and existing skills when a discover refresh fails', async () => {
      vi.mocked(publicSkillsApi.list).mockResolvedValueOnce(pubPage(mockPublicSkills, 3))
      render(<SkillsPage />)
      await screen.findByText('Dialogue Expert')
      expect(screen.getByRole('button', { name: 'loadMore' })).toBeInTheDocument()

      vi.mocked(publicSkillsApi.list).mockRejectedValueOnce(new Error('offline'))
      const search = screen.getByTestId('public-skill-search')
      fireEvent.change(search, { target: { value: 'dialogue' } })
      const alert = await screen.findByRole('alert', {}, { timeout: 2000 })
      expect(search).toHaveValue('dialogue')
      expect(screen.getByText('Dialogue Expert')).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'loadMore' })).not.toBeInTheDocument()

      await userEvent.click(within(alert).getByRole('button', { name: 'Retry' }))
      await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
      expect(publicSkillsApi.list).toHaveBeenLastCalledWith(expect.objectContaining({ search: 'dialogue', page: 1 }))
      expect(search).toHaveValue('dialogue')
    })

    it('shows backend error toast on save failure, fallback toast on non-API delete failure, and toast on public add failure', async () => {
      vi.mocked(publicSkillsApi.add).mockRejectedValueOnce(new Error('服务器开小差了'))
      render(<SkillsPage />)
      await screen.findByText('Dialogue Expert')
      await userEvent.click(screen.getAllByRole('button', { name: /add$/i })[0])
      await waitFor(() => expect(toast.error).toHaveBeenCalledWith('服务器开小差了'))

      vi.mocked(skillsApi.create).mockRejectedValueOnce(new ApiError(422, 'ERR_SKILL_PACKAGE_INVALID', undefined, '技能名称不能超过 100 个字符'))
      await userEvent.click(screen.getByRole('button', { name: /my skills/i }))
      await screen.findByText('Writing Assistant')
      await userEvent.click(screen.getByRole('button', { name: /create$/i }))
      await userEvent.type(screen.getByPlaceholderText('Skill name'), 'Too long')
      await userEvent.type(screen.getByPlaceholderText('Detailed instructions'), 'do something')
      await userEvent.click(screen.getByRole('button', { name: /save/i }))
      await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('技能名称不能超过 100 个字符')))
      expect(screen.getByPlaceholderText('Skill name')).toHaveValue('Too long')
      await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))

      vi.mocked(skillsApi.delete).mockRejectedValueOnce('boom')
      const actions = within(cardOf('Writing Assistant')).getByTestId('skill-card-actions')
      const actionLabels = within(actions).getAllByRole('button').map((b) => b.getAttribute('aria-label'))
      expect(actionLabels[actionLabels.length - 1]).toBe('Delete Skill')
      expect(actionLabels.indexOf('Delete Skill')).toBeGreaterThan(actionLabels.indexOf('skills:expand'))
      await userEvent.click(within(actions).getByRole('button', { name: 'Delete Skill' }))
      await userEvent.click(await screen.findByRole('button', { name: 'Delete' }))
      await waitFor(() => expect(toast.error).toHaveBeenCalledWith('skills:errors.deleteFailed'))
    })

    it('distinguishes empty discover library from failed search and supports clearFilters', async () => {
      vi.mocked(publicSkillsApi.list).mockResolvedValue(pubPage([]))
      render(<SkillsPage />)

      expect(await screen.findByText('noDiscoverableSkills')).toBeInTheDocument()
      expect(screen.getByText('noDiscoverableSkillsHint')).toBeInTheDocument()
      expect(screen.queryByText('No skills found')).not.toBeInTheDocument()

      await userEvent.click(screen.getByRole('button', { name: 'createSkill' }))
      expect(await screen.findByText('Create Skill')).toBeInTheDocument()
      await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))

      fireEvent.change(screen.getByTestId('public-skill-search'), { target: { value: '不存在' } })
      expect(screen.queryByText('No skills found')).not.toBeInTheDocument()
      expect(screen.getByText('noDiscoverableSkills')).toBeInTheDocument()

      expect(await screen.findByText('No skills found')).toBeInTheDocument()
      expect(screen.queryByText('noDiscoverableSkills')).not.toBeInTheDocument()

      await userEvent.click(screen.getByRole('button', { name: 'skills:clearFilters' }))
      expect(screen.getByTestId('public-skill-search')).toHaveValue('')
    })
  })

  describe('Official skill instructions & disclosure', () => {
    const hiddenOfficial: PublicSkill = {
      ...mockPublicSkills[0], instructions: '', instructions_hidden: true,
      description: 'Expert at writing dialogue, with a long scenario description',
    }

    it('shows official usage guidance once without disclosure or detail fetch', async () => {
      vi.mocked(publicSkillsApi.list).mockResolvedValue(pubPage([
        mockPublicSkills[0],
        { ...mockPublicSkills[0], id: 'official-2', name: 'Character Expert', instructions_truncated: true },
      ]))
      render(<SkillsPage />)
      await screen.findByText('Dialogue Expert')
      expect(screen.queryByRole('button', { name: /expand/i })).not.toBeInTheDocument()
      expect(screen.queryByText('Write natural dialogue.')).not.toBeInTheDocument()
      expect(screen.getAllByText('officialUsageHint')).toHaveLength(1)
      expect(publicSkillsApi.get).not.toHaveBeenCalled()
    })

    it('hides disclosure for blank community instructions and fetches full instructions when truncated', async () => {
      vi.mocked(publicSkillsApi.list).mockResolvedValueOnce(pubPage([{ ...mockPublicSkills[1], instructions: '  ' }]))
      const { unmount } = render(<SkillsPage />)
      await screen.findByText('World Builder')
      expect(screen.queryByRole('button', { name: /expand/i })).not.toBeInTheDocument()
      expect(screen.queryByText('officialUsageHint')).not.toBeInTheDocument()
      unmount()

      vi.mocked(publicSkillsApi.list).mockResolvedValueOnce(pubPage([{ ...mockPublicSkills[1], instructions: 'Preview only', instructions_truncated: true }]))
      vi.mocked(publicSkillsApi.get).mockResolvedValue({ ...mockPublicSkills[1], instructions: 'The complete instructions' })
      render(<SkillsPage />)
      await screen.findByText('World Builder')
      await userEvent.click(screen.getByRole('button', { name: /expand/i }))
      expect(await screen.findByText('The complete instructions')).toBeInTheDocument()
      expect(publicSkillsApi.get).toHaveBeenCalledWith('public-2')
    })

    it('hides official instructions on discover and keeps added official skills read-only without export', async () => {
      vi.mocked(publicSkillsApi.list).mockResolvedValue(pubPage([hiddenOfficial, mockPublicSkills[1]]))
      vi.mocked(skillsApi.mySkills).mockResolvedValue(myResp(mockUserSkills, [{ ...mockAddedSkills[0], instructions: '', instructions_hidden: true }]))
      render(<SkillsPage />)
      await screen.findByText('Dialogue Expert')
      expect(screen.getByText(hiddenOfficial.description)).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /expandDetails/ })).not.toBeInTheDocument()
      expect(publicSkillsApi.get).not.toHaveBeenCalled()
      await userEvent.click(screen.getByRole('button', { name: /^Expand$/ }))
      expect(await screen.findByText('Create detailed world settings.')).toBeInTheDocument()

      await userEvent.click(screen.getByRole('button', { name: /my skills/i }))
      await screen.findByText('Plot Twist Generator')
      const addedCard = cardOf('Plot Twist Generator')
      expect(within(addedCard).queryByRole('button', { name: 'skills:export.button' })).not.toBeInTheDocument()
      expect(within(addedCard).queryByTitle('skills:expandDetails')).not.toBeInTheDocument()
      expect(skillsApi.listResources).not.toHaveBeenCalled()

      const ownCard = cardOf('Writing Assistant')
      expect(within(ownCard).getByRole('button', { name: 'skills:export.button' })).toBeInTheDocument()
      await userEvent.click(within(ownCard).getByRole('button', { name: 'Edit Skill' }))
      expect(await screen.findByDisplayValue('You are a writing assistant.')).not.toHaveAttribute('readonly')
    })
  })

  describe('Header actions, empty states, touch targets, and batch selection UX', () => {
    const getPrimaryButtons = () =>
      screen.getAllByRole('button').filter((btn) => btn.className.includes('bg-[hsl(var(--primary))]'))

    it('groups Import (ghost) and Create (primary) in the header on both tabs and keeps filter pills content-sized', async () => {
      render(<SkillsPage />)
      await screen.findByText('Dialogue Expert')

      const importBtn = screen.getByRole('button', { name: 'Import' })
      const createBtn = screen.getByRole('button', { name: 'Create' })
      expect(importBtn.parentElement).toBe(createBtn.parentElement)
      expect(importBtn.className).toContain('border-transparent!')
      expect(importBtn.className).not.toContain('bg-[hsl(var(--bg-secondary))]')
      expect(createBtn.className).toContain('bg-[hsl(var(--primary))]')
      expect(getPrimaryButtons()).toHaveLength(1)
      expect(screen.getByRole('button', { name: 'Discover' }).parentElement?.className).toContain('self-start')

      await userEvent.click(createBtn)
      expect(await screen.findByRole('dialog', { name: 'Create Skill' })).toBeInTheDocument()
      await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

      await userEvent.click(screen.getByRole('button', { name: 'My Skills' }))
      await screen.findByText('Writing Assistant')
      expect(screen.getAllByRole('button', { name: 'Create' })).toHaveLength(1)
      expect(getPrimaryButtons()).toHaveLength(1)
    })

    it('renders compact empty card when user has 0 custom skills but has added skills, and single primary CTA when all empty', async () => {
      vi.mocked(skillsApi.mySkills).mockResolvedValueOnce(myResp([], mockAddedSkills))
      const { unmount } = await openMySkills('Plot Twist Generator')

      const compactEmpty = screen.getByTestId('empty-user-skills-compact')
      expect(within(compactEmpty).getByText('No skills yet')).toBeInTheDocument()
      expect(within(compactEmpty).getByText('Save writing rules you reuse as skills')).toBeInTheDocument()
      expect(compactEmpty.querySelector('svg.lucide-zap')).toBeInTheDocument()
      expect(compactEmpty.querySelector('svg.lucide-search')).not.toBeInTheDocument()
      const emptyCta = within(compactEmpty).getByRole('button', { name: 'Create your first skill' })
      expect(emptyCta.className).toContain('bg-[hsl(var(--bg-secondary))]')
      expect(getPrimaryButtons()).toHaveLength(1)
      await userEvent.click(emptyCta)
      expect(await screen.findByRole('dialog', { name: 'Create Skill' })).toBeInTheDocument()
      unmount()

      vi.mocked(publicSkillsApi.list).mockResolvedValueOnce(pubPage([]))
      vi.mocked(skillsApi.mySkills).mockResolvedValueOnce(myResp([], []))
      render(<SkillsPage />)
      await screen.findByText('noDiscoverableSkills')
      expect(getPrimaryButtons()).toHaveLength(1)
      expect(screen.getByRole('button', { name: 'createSkill' }).className).toContain('bg-[hsl(var(--bg-secondary))]')

      await userEvent.click(screen.getByRole('button', { name: 'My Skills' }))
      await screen.findByText('No skills yet')
      expect(screen.getByText('Save writing rules you reuse as skills')).toBeInTheDocument()
      expect(screen.queryByPlaceholderText('Search my skills')).not.toBeInTheDocument()
      expect(getPrimaryButtons()).toHaveLength(1)
      expect(screen.queryByTestId('empty-user-skills-compact')).not.toBeInTheDocument()
      expect(document.querySelector('svg.lucide-zap')).toBeInTheDocument()
      expect(document.querySelector('svg.lucide-search')).not.toBeInTheDocument()
    })

    it('integrates Select All beside Search, reveals contextual selection bar, and isolates Remove on AddedSkillCard', async () => {
      vi.mocked(skillsApi.batchUpdate).mockResolvedValueOnce({ updated: 3 })
      await openMySkills()

      const toggles = screen.getAllByTestId('skill-selection-toggle')
      expect(toggles.length).toBeGreaterThan(0)
      for (const toggle of toggles) {
        expect(toggle).toHaveAttribute('type', 'button')
        expect(toggle.getAttribute('aria-label')).toBeTruthy()
        expect(toggle).toHaveClass('min-h-11', 'min-w-11')
      }

      const addedLabels = within(within(cardOf('Plot Twist Generator')).getByTestId('skill-card-actions'))
        .getAllByRole('button').map((b) => b.getAttribute('aria-label'))
      expect(addedLabels[addedLabels.length - 1]).toBe('Remove')
      expect(addedLabels.indexOf('Remove')).toBeGreaterThan(addedLabels.indexOf('skills:expand'))

      const searchInput = screen.getByPlaceholderText('Search my skills')
      const selectAllBtn = screen.getByRole('button', { name: 'Select All' })
      expect(selectAllBtn.parentElement).toBe(searchInput.closest('.relative')?.parentElement)
      expect(selectAllBtn).toHaveAttribute('aria-pressed', 'false')
      expect(screen.queryByTestId('skills-selection-bar')).not.toBeInTheDocument()

      const addedCard = screen.getByRole('heading', { name: 'Plot Twist Generator' }).closest('[data-testid="skill-card"]') as HTMLElement
      await userEvent.click(within(addedCard).getByTestId('skill-selection-toggle'))
      expect(addedCard.className).toContain('bg-[hsl(var(--bg-secondary))]')
      expect(addedCard.className).toContain('ring-[hsl(var(--accent-primary)/0.25)]')

      const selectionBar = screen.getByTestId('skills-selection-bar')
      expect(within(selectionBar).getByText('1 selected')).toBeInTheDocument()
      await userEvent.click(within(selectionBar).getByRole('button', { name: 'Clear' }))
      expect(screen.queryByTestId('skills-selection-bar')).not.toBeInTheDocument()

      await userEvent.click(selectAllBtn)
      expect(selectAllBtn).toHaveAttribute('aria-pressed', 'true')
      await userEvent.click(within(screen.getByTestId('skills-selection-bar')).getByRole('button', { name: 'Delete' }))
      const confirmDialog = await screen.findByRole('dialog', { name: 'Delete Skills' })
      await userEvent.click(within(confirmDialog).getByRole('button', { name: 'Delete' }))
      await waitFor(() => expect(skillsApi.batchUpdate).toHaveBeenCalledWith(['skill-1', 'skill-2', 'added-1'], 'delete'))
    })

    it('checks visible-item membership for Select All and hides selection bar on empty search results', async () => {
      vi.mocked(skillsApi.mySkills)
        .mockResolvedValueOnce(myResp())
        .mockResolvedValueOnce(myResp([mockUserSkills[1]], []))
        .mockResolvedValueOnce(myResp([], []))
      await openMySkills()

      const firstCard = screen.getByRole('heading', { name: 'Writing Assistant' }).closest('[data-testid="skill-card"]') as HTMLElement
      await userEvent.click(within(firstCard).getByTestId('skill-selection-toggle'))

      const searchInput = screen.getByPlaceholderText('Search my skills')
      fireEvent.change(searchInput, { target: { value: 'Character' } })
      await waitFor(() => {
        expect(screen.queryByText('Writing Assistant')).not.toBeInTheDocument()
        expect(screen.getByText('Character Builder')).toBeInTheDocument()
      }, { timeout: 1000 })

      const selectAllBtn = screen.getByRole('button', { name: 'Select All' })
      expect(selectAllBtn).toHaveAttribute('aria-pressed', 'false')
      await userEvent.click(selectAllBtn)
      expect(selectAllBtn).toHaveAttribute('aria-pressed', 'true')
      const secondCard = screen.getByRole('heading', { name: 'Character Builder' }).closest('[data-testid="skill-card"]') as HTMLElement
      expect(within(secondCard).getByTestId('skill-selection-toggle')).toHaveAttribute('aria-pressed', 'true')

      fireEvent.change(searchInput, { target: { value: 'nonexistent-xyz' } })
      await waitFor(() => expect(screen.queryByText('Character Builder')).not.toBeInTheDocument(), { timeout: 1000 })
      expect(screen.queryByTestId('skills-selection-bar')).not.toBeInTheDocument()
    })

    it('gives header actions, Select All, and contextual selection bar 44px touch targets on mobile', async () => {
      mediaState.isMobile = true
      await openMySkills()

      expect(screen.getByRole('button', { name: 'Import' })).toHaveClass('min-h-[44px]')
      expect(screen.getByRole('button', { name: 'Create' })).toHaveClass('min-h-[44px]')
      const selectAllBtn = screen.getByRole('button', { name: 'Select All' })
      expect(selectAllBtn).toHaveClass('min-h-[44px]')

      await userEvent.click(selectAllBtn)
      const selectionBar = screen.getByTestId('skills-selection-bar')
      expect(within(selectionBar).getByRole('button', { name: 'Clear' })).toHaveClass('min-h-[44px]')
      expect(within(selectionBar).getByRole('button', { name: 'Delete' })).toHaveClass('min-h-[44px]')
    })
  })
})
