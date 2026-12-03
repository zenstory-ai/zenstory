import { test, expect, type Page, type TestInfo } from '@playwright/test';
import { mockResponsiveApp, responsiveProjects, responsiveUser } from './fixtures-responsive';

type FakeFile = {
  id: string; project_id: string; title: string; content: string;
  file_type: string; parent_id: string; order: number; metadata: null;
  created_at: string; updated_at: string;
};
type RequestRecord = { method: string; path: string; body: Record<string, unknown> | null };
type Fixture = {
  requests: RequestRecord[]; blocked: string[]; errors: string[];
  files: Record<string, FakeFile>; conflict: boolean;
  abortPut: boolean;
  defer: boolean; release: () => void; observations: Record<string, unknown>; locale: 'en' | 'zh';
};
const fixtures = new WeakMap<Page, Fixture>();
const projectA = responsiveProjects[0].id;
const projectB = responsiveProjects[1].id;
const token0 = '2026-10-06T10:00:00.000Z';
const textarea = (page: Page) => page.locator('[data-editor-scroll-container="true"] textarea');
const titleInput = (page: Page) => page.getByPlaceholder("Enter title");
// The fixture account is on the free plan; message cost stays in the button title tooltip.
const humanizeLabel = { en: 'Humanize', zh: '去AI味' } as const;
const humanizeSelectionLabel = { en: 'Humanize (Selection)', zh: '去AI味（选区）' } as const;
const puts = (f: Fixture) => f.requests.filter(r => r.method === 'PUT');
const wordCount = (text: string) => (text.match(/[\u4e00-\u9fa5]/g) || []).length + (text.match(/[a-zA-Z]+/g) || []).length;

async function layoutStyles(page: Page, saveLabel = 'Save') {
  return page.evaluate((saveLabel) => {
    const snapshot = (el: Element | null) => {
      if (!el) return null;
      const style = getComputedStyle(el);
      const box = el.getBoundingClientRect();
      return { className: el.getAttribute('class'), display: style.display, position: style.position, width: style.width, height: style.height, zIndex: style.zIndex, overflowX: style.overflowX, overflowY: style.overflowY, flexWrap: style.flexWrap, gap: style.gap, fontSize: style.fontSize, box: { x: box.x, y: box.y, width: box.width, height: box.height } };
    };
    const header = document.querySelector('header');
    const save = Array.from(document.querySelectorAll('button')).find(el => el.textContent?.trim() === saveLabel);
    const stylesheets = Array.from(document.styleSheets).map(sheet => {
      let text = '';
      let rules = 0;
      try { rules = sheet.cssRules.length; text = Array.from(sheet.cssRules).map(rule => rule.cssText).join('\n'); } catch { /* blocked external sheet has no readable rules */ }
      return { href: sheet.href, rules, utilities: Object.fromEntries(['hidden', 'md:flex', 'w-80', 'h-12', 'z-50', 'flex'].map(name => [name, text.includes('.' + CSS.escape(name) + ' {')])) };
    });
    return {
      stylesheets,
      header: snapshot(header),
      logos: Array.from(document.querySelectorAll('[data-testid="header-logo-button"] > div')).map(snapshot),
      desktopActions: snapshot(Array.from(header?.querySelectorAll('*') ?? []).find(el => el.classList.contains('hidden') && el.classList.contains('md:flex')) ?? null),
      dropdown: snapshot(header?.querySelector('.top-full') ?? null),
      footer: snapshot(save?.parentElement?.parentElement ?? null),
      footerActions: snapshot(save?.parentElement ?? null),
      save: snapshot(save ?? null),
    };
  }, saveLabel);
}

async function fixture(page: Page, content = '你好 world\n\n第二段 story', locale: 'en' | 'zh' = 'en'): Promise<Fixture> {
  await mockResponsiveApp(page, null, 'free', locale);
  let release = () => {};
  const gate = new Promise<void>(resolve => { release = resolve; });
  const files: Record<string, FakeFile> = {};
  for (const [id, project_id, title] of [['A', projectA, 'Chapter Alpha'], ['B', projectA, 'Chapter Beta'], ['C', projectB, 'Chapter Gamma']]) {
    files[id] = { id, project_id, title, content: id === 'A' ? content : `${title} body`, file_type: 'draft', parent_id: `folder-${project_id}`, order: 0, metadata: null, created_at: token0, updated_at: token0 };
  }
  const f: Fixture = { files, requests: [], blocked: [], errors: [], conflict: false, abortPut: false, defer: false, release, observations: {}, locale };
  fixtures.set(page, f);
  page.on('pageerror', err => f.errors.push(err.message));
  const origin = new URL(test.info().project.use.baseURL as string).origin;
  await page.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (!url.pathname.startsWith('/api/')) {
      if (url.origin === origin) return route.continue();
      f.blocked.push(`${request.method()} ${url.origin}${url.pathname}`);
      return route.abort('blockedbyclient');
    }
    const method = request.method();
    const body = request.postData() ? JSON.parse(request.postData()!) as Record<string, unknown> : null;
    f.requests.push({ method, path: url.pathname, body });
    const fulfill = (data: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(data) });
    const fileId = url.pathname.match(/^\/api\/v1\/files\/([^/]+)$/)?.[1];
    if (fileId && files[fileId]) {
      if (method === 'GET') return fulfill(files[fileId]);
      if (method === 'PUT') {
        const delayed = f.defer;
        const conflict = f.conflict;
        if (delayed) await gate;
        if (f.abortPut) return route.abort('failed');
        if (conflict) return fulfill({ error_code: 'ERR_CONFLICT', error_message: 'Fixture stale write', error_detail: { reason: 'stale_write', current_content: 'External server text', current_updated_at: '2026-10-06T10:00:02.000Z' } }, 409);
        files[fileId] = { ...files[fileId], ...body, updated_at: `2026-10-06T10:00:${String(puts(f).length).padStart(2, '0')}.000Z` } as FakeFile;
        return fulfill(files[fileId]);
      }
    }
    const versionsFile = url.pathname.match(/^\/api\/v1\/files\/([^/]+)\/versions$/)?.[1];
    if (versionsFile && files[versionsFile] && method === 'GET') {
      const version = (version_number: number, change_type: string) => ({ id: `${versionsFile}-v${version_number}`, file_id: versionsFile, project_id: files[versionsFile].project_id, version_number, is_base_version: version_number === 1, word_count: 3, char_count: 12, change_type, change_source: 'user', lines_added: 1, lines_removed: 0, created_at: token0 });
      return fulfill({ versions: [version(2, 'edit'), version(1, 'create')], total: 2, file_id: versionsFile, file_title: files[versionsFile].title, current_version_number: 2 });
    }
    const rollback = url.pathname.match(/^\/api\/v1\/files\/([^/]+)\/versions\/(\d+)\/rollback$/);
    if (rollback && files[rollback[1]] && method === 'POST') {
      files[rollback[1]] = { ...files[rollback[1]], content: `Restored v${rollback[2]} body`, updated_at: '2026-10-06T10:00:30.000Z' };
      return fulfill({ success: true, message: 'ok', file_id: rollback[1], restored_version: Number(rollback[2]), new_version_number: 3, snapshot_created: true, version_quota_exceeded: false });
    }
    const treeProject = url.pathname.match(/^\/api\/v1\/projects\/([^/]+)\/file-tree$/)?.[1];
    if (treeProject && method === 'GET') {
      return fulfill({ tree: [{ id: `folder-${treeProject}`, title: 'Drafts', file_type: 'folder', metadata: { folder_type: 'draft' }, parent_id: null, order: 0, children: Object.values(files).filter(file => file.project_id === treeProject).map(file => ({ ...file, children: [] })) }] });
    }
    if (method === 'POST' && url.pathname.endsWith('/agent/suggest')) return fulfill({ suggestions: [] });
    if (method === 'POST' && url.pathname === '/api/v1/activation/events') return fulfill({ recorded: true });
    // The chat panel asks on mount whether a round of this account is still running.
    if (method === 'GET' && url.pathname === '/api/v1/agent/runs/status') return fulfill({ state: 'idle', run: null });
    if (method === 'GET' && url.pathname === '/api/v1/projects') return fulfill(responsiveProjects);
    if (method === 'GET' && url.pathname === '/api/v1/project-templates') return fulfill({});
    if (method === 'GET' && /^\/api\/v1\/projects\/[^/]+$/.test(url.pathname)) return fulfill(responsiveProjects.find(p => p.id === url.pathname.split('/').at(-1)));
    if (method === 'GET' && /^\/api\/v1\/projects\/[^/]+\/bootstrap$/.test(url.pathname)) return fulfill({ detail: 'Not Found' }, 404);
    // Reuse only auxiliary GET fakes from the existing safe responsive fixture.
    if (method === 'GET' && url.pathname === '/api/v1/workspace/first-work') return route.fallback();
    if (method === 'GET' && /auth\/me|subscription\/|persona|skills|points|\/recent$|\/agent\/suggest$|materials|attachments/.test(url.pathname)) return route.fallback();
    f.blocked.push(`${method} ${url.origin}${url.pathname}`);
    return route.abort('blockedbyclient');
  });
  return f;
}
async function openA(page: Page) {
  await page.goto(`/project/${projectA}?file=A`);
  await expect(titleInput(page)).toHaveValue('Chapter Alpha');
  await expect(textarea(page)).toHaveCount(1);
}
async function selectFile(page: Page, name: string) {
  const tab = page.locator('#files-tab');
  if (await tab.count()) await tab.click();
  await page.getByText(name, { exact: true }).first().click();
}
async function receipt(page: Page, info: TestInfo) {
  const f = fixtures.get(page);
  if (!f) return;
  f.release();
  f.observations.computedStyles = await layoutStyles(page, f.locale === 'zh' ? '保存' : 'Save');
  await info.attach('offline-receipt', { body: JSON.stringify({ browser: page.context().browser()?.version(), viewport: page.viewportSize(), ...f, release: undefined }, null, 2), contentType: 'application/json' });
  expect(f.blocked.filter(url => !url.startsWith('GET https://fonts.googleapis.com/')), 'No unexpected API/static request is needed; Google Fonts remains intentionally blocked').toEqual([]);
  expect(f.errors).toEqual([]);
}
test.afterEach(async ({ page }, info) => receipt(page, info));

for (const width of [390, 768, 1440]) {
  test(`read failure keeps saved files and history distinct from empty at ${width}px`, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 900 });
    const locale = width === 390 ? 'zh' : 'en';
    const f = await fixture(page, 'Saved manuscript stays intact.', locale);
    let treeRecovered = false;
    let chatRecovered = false;
    const readRequests: { path: string; method: string }[] = [];
    await page.route('**/api/v1/projects/*/file-tree', async route => {
      readRequests.push({ path: new URL(route.request().url()).pathname, method: route.request().method() });
      if (treeRecovered) return route.fallback();
      return route.fulfill({ status: 502, contentType: 'application/json', body: '{}' });
    });
    await page.route('**/api/v1/chat/session/*/recent?*', async route => {
      readRequests.push({ path: new URL(route.request().url()).pathname, method: route.request().method() });
      return route.fulfill({ status: chatRecovered ? 200 : 502, contentType: 'application/json', body: JSON.stringify(
        chatRecovered ? Array.from({ length: 4 }, (_, index) => ({
          id: `saved-message-${index}`, session_id: 'saved-session', role: index % 2 ? 'assistant' : 'user',
          content: `Saved conversation ${index + 1}`, created_at: token0,
        })) : {},
      ) });
    });
    await page.goto(`/project/${projectA}?file=A`);
    if (width < 768) await page.locator('#chat-tab').click();
    const chatError = page.getByTestId('message-list').getByRole('alert');
    await expect(chatError).toContainText(locale === 'zh' ? '对话暂时没能加载，请重试' : "Couldn't load this chat. Please try again.");
    await expect(page.getByText(locale === 'zh' ? '我是你的创作伙伴，有什么可以帮你的？' : "I'm your creative partner. How can I help?", { exact: true })).toHaveCount(0);
    const input = page.getByTestId('chat-input');
    await input.fill('Keep this local cutover draft');
    await expect(page.getByTestId('send-button')).toBeDisabled();
    await page.screenshot({ path: info.outputPath(`read-error-chat-${width}.png`), fullPage: true, animations: 'disabled' });
    chatRecovered = true;
    await chatError.getByRole('button', { name: locale === 'zh' ? '重试' : 'Retry', exact: true }).click();
    await expect(page.getByText('Saved conversation 4', { exact: true })).toBeVisible();
    await expect(input).toHaveValue('Keep this local cutover draft');
    if (width < 768) await page.locator('#files-tab').click();
    const treeError = page.getByRole('alert').filter({ hasText: locale === 'zh' ? '文件暂时没能加载，请重试' : "Couldn't load files. Please try again." });
    await expect(treeError).toBeVisible();
    const retry = treeError.getByRole('button', { name: locale === 'zh' ? '重试' : 'Retry', exact: true });
    const bounds = await retry.boundingBox();
    expect(bounds?.height).toBeGreaterThanOrEqual(44);
    expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(width);
    await page.screenshot({ path: info.outputPath(`read-error-files-${width}.png`), fullPage: true, animations: 'disabled' });
    treeRecovered = true;
    await retry.click();
    await expect(page.getByText('Chapter Alpha', { exact: true }).first()).toBeVisible();
    await expect(treeError).toHaveCount(0);
    expect(readRequests.every(request => request.method === 'GET')).toBe(true);
    expect(f.requests.filter(request => /\/agent\/(suggest|stream)$/.test(request.path))).toEqual([]);
    expect(puts(f)).toEqual([]);
    expect(f.files.A.content).toBe('Saved manuscript stays intact.');
    await page.screenshot({ path: info.outputPath(`read-recovered-${width}.png`), fullPage: true, animations: 'disabled' });
  });
}

test('actual textarea: counts, native undo, clean shortcut, manual/debounce saves and file switch', async ({ page }) => {
  const f = await fixture(page);
  await openA(page);
  const input = textarea(page);
  await expect(page.getByText('Words 7', { exact: true })).toBeVisible();
  await expect(page.getByText('Paragraphs 2', { exact: true })).toBeVisible();
  await input.click();
  await input.press('ControlOrMeta+s');
  expect(puts(f)).toHaveLength(0);
  await input.press('ControlOrMeta+End');
  await page.keyboard.type('x');
  await input.press('ControlOrMeta+z');
  await expect(input).toHaveValue('你好 world\n\n第二段 story');
  await titleInput(page).fill('Renamed Alpha');
  await input.fill('Local draft 一 two');
  await expect(page.getByText('Unsaved', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect.poll(() => puts(f).length).toBe(1);
  expect(puts(f)[0].body).toMatchObject({ title: 'Renamed Alpha', content: 'Local draft 一 two', base_updated_at: token0 });
  await expect(page.getByText('Saved just now', { exact: true })).toBeVisible();
  await input.fill('Debounced draft 二 three');
  await expect.poll(() => puts(f).length, { timeout: 6000 }).toBe(2);
  expect(puts(f)[1].body).toMatchObject({ content: 'Debounced draft 二 three', base_updated_at: '2026-10-06T10:00:01.000Z' });
  await selectFile(page, 'Chapter Beta');
  await expect(titleInput(page)).toHaveValue('Chapter Beta');
  await selectFile(page, 'Renamed Alpha');
  await expect(input).toHaveValue('Debounced draft 二 three');
  f.observations = { nativeUndo: true, cleanShortcutPutCount: 0, manualAndDebouncePutCount: 2, returnedTokenAdvanced: true };
});

test('chunk refresh draft waits for an explicit comparison before replacing newer server text', async ({ page }) => {
  const f = await fixture(page);
  const recoveryKey = [
    'zenstory:editor-draft-recovery:v1',
    responsiveUser.id,
    projectA,
    'A',
  ].map((part, index) => index === 0 ? part : encodeURIComponent(part)).join(':');
  await page.addInitScript(({ key, snapshot }) => {
    localStorage.setItem(key, JSON.stringify(snapshot));
  }, {
    key: recoveryKey,
    snapshot: {
      schema: 1,
      userId: responsiveUser.id,
      projectId: projectA,
      fileId: 'A',
      title: 'Recovered chapter title',
      content: 'Recovered local body before refresh',
      baseUpdatedAt: 'older-server-token',
      capturedAt: '2026-10-07T08:00:00.000Z',
      reason: 'chunk-reload',
    },
  });

  await openA(page);
  await expect(textarea(page)).toHaveValue('你好 world\n\n第二段 story');
  await expect(page.getByRole('alert')).toContainText('differs from the latest server version');
  await page.getByText('Compare versions', { exact: true }).click();
  await expect(page.getByText('Latest server version', { exact: true })).toBeVisible();
  await expect(page.getByText('Unsaved local draft from last time', { exact: true })).toBeVisible();
  await expect(page.getByTestId('editor-panel').getByText('Chapter Alpha', { exact: true })).toBeVisible();
  await expect(page.getByText('Recovered chapter title', { exact: true })).toBeVisible();
  await expect(page.getByText('Recovered local body before refresh', { exact: true })).toBeVisible();
  expect(puts(f)).toHaveLength(0);

  await page.getByRole('button', { name: 'Restore local draft', exact: true }).click();
  await expect(textarea(page)).toHaveValue('Recovered local body before refresh');
  await expect(titleInput(page)).toHaveValue('Recovered chapter title');
  await expect(page.getByRole('status').filter({ hasText: 'was restored' })).toBeVisible();
  await page.waitForTimeout(3200);
  expect(puts(f), 'restoring after comparison must not auto-PUT').toHaveLength(0);

  await page.getByTestId('header-logo-button').click();
  await expect(page).toHaveURL('/dashboard');
  expect(puts(f), 'leaving after restore must retain the draft locally without a PUT').toHaveLength(0);
  await page.goBack();
  await expect(textarea(page)).toHaveValue('Recovered local body before refresh');
  await expect(page.getByRole('status').filter({ hasText: 'was restored' })).toBeVisible();
  expect(puts(f)).toHaveLength(0);

  await selectFile(page, 'Chapter Beta');
  await expect(textarea(page)).toHaveValue('Recovered local body before refresh');
  await expect(page.getByText('Save your changes before switching files.', { exact: true })).toBeVisible();
  expect(puts(f)).toHaveLength(0);
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect.poll(() => puts(f).length).toBe(1);
  expect(puts(f)[0].body).toMatchObject({ content: 'Recovered local body before refresh', base_updated_at: token0 });
  await selectFile(page, 'Chapter Beta');
  await expect(titleInput(page)).toHaveValue('Chapter Beta');
  await selectFile(page, 'Recovered chapter title');

  await textarea(page).fill('Recovered local body edited after restore');
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect.poll(() => puts(f).length).toBe(2);
  expect(puts(f)[1].body).toMatchObject({
    title: 'Recovered chapter title',
    content: 'Recovered local body edited after restore',
    base_updated_at: '2026-10-06T10:00:01.000Z',
  });
  await expect.poll(() => page.evaluate((key) => localStorage.getItem(key), recoveryKey)).toBeNull();
  f.observations = { comparedBeforeRestore: true, noAutomaticPut: true, retainedWithoutPutOnLeave: true, explicitSavePermitsFileSwitch: true, clearedAfterEditedSave: true };
});

test('ordinary reload within autosave debounce restores the latest local draft', async ({ page }) => {
  const f = await fixture(page);
  await openA(page);
  await titleInput(page).fill('Title typed before reload');
  await textarea(page).fill('Body typed immediately before reload');
  await expect(page.getByText('Unsaved', { exact: true })).toBeVisible();
  // The existing unmount flush may still attempt a PUT, but unload-time
  // network completion is not a safety boundary. Make that request fail so
  // this test proves recovery comes from the synchronous local snapshot.
  f.abortPut = true;
  const beforeReloadRequestCount = f.requests.length;

  await page.reload();

  await expect(titleInput(page)).toHaveValue('Title typed before reload');
  await expect(textarea(page)).toHaveValue('Body typed immediately before reload');
  await expect(page.getByRole('status').filter({ hasText: 'was restored' })).toBeVisible();
  const reloadFileGetIndex = f.requests.findIndex((request, index) =>
    index >= beforeReloadRequestCount && request.method === 'GET' && request.path === '/api/v1/files/A');
  expect(reloadFileGetIndex, 'the reloaded editor must read its server baseline').toBeGreaterThanOrEqual(beforeReloadRequestCount);
  expect(f.requests.slice(reloadFileGetIndex).filter(request => request.method === 'PUT'),
    'the recovered draft must not auto-PUT after the reloaded server baseline is read').toHaveLength(0);
  expect(f.files.A).toMatchObject({ title: 'Chapter Alpha', content: '你好 world\n\n第二段 story' });
  f.observations = { ordinaryReloadRecoveredBeforeDebounce: true, unloadPutCount: puts(f).length, serverUnchanged: true };
});

for (const viewport of [
  { name: 'phone', width: 390, height: 844 },
  { name: 'desktop', width: 1440, height: 900 },
] as const) {
  test(`recovery notice keeps the editor footer reachable on ${viewport.name}`, async ({ page }, info) => {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    const f = await fixture(page, Array.from({ length: 40 }, (_, index) => `Server paragraph ${index + 1}`).join('\n\n'));
    const recoveredContent = Array.from({ length: 40 }, (_, index) => `Recovered paragraph ${index + 1}`).join('\n\n');
    const recoveryKey = [
      'zenstory:editor-draft-recovery:v1',
      responsiveUser.id,
      projectA,
      'A',
    ].map((part, index) => index === 0 ? part : encodeURIComponent(part)).join(':');
    await page.addInitScript(({ key, snapshot }) => {
      localStorage.setItem(key, JSON.stringify(snapshot));
    }, {
      key: recoveryKey,
      snapshot: {
        schema: 1,
        userId: responsiveUser.id,
        projectId: projectA,
        fileId: 'A',
        title: 'Recovered chapter title',
        content: recoveredContent,
        baseUpdatedAt: 'older-server-token',
        capturedAt: '2026-10-07T08:00:00.000Z',
        reason: 'chunk-reload',
      },
    });

    await openA(page);
    await page.getByText('Compare versions', { exact: true }).click();

    const panel = page.locator('[data-testid="editor-panel"], #editor-panel');
    const editorScroll = panel.locator('[data-editor-scroll-container="true"]');
    const footer = panel.getByRole('button', { name: 'Save', exact: true }).locator('xpath=../..');
    await expect(editorScroll).toBeVisible();
    await expect(footer).toBeVisible();
    const geometry = await Promise.all([panel.boundingBox(), editorScroll.boundingBox(), footer.boundingBox()]);
    expect(geometry.every(Boolean), 'all editor layout boxes are measurable').toBe(true);
    const [panelBox, scrollBox, footerBox] = geometry as NonNullable<(typeof geometry)[number]>[];
    expect(scrollBox.height, 'the manuscript keeps an internal scrolling viewport').toBeGreaterThan(80);
    expect(footerBox.y + footerBox.height, 'the Save/Versions footer stays inside the editor panel').toBeLessThanOrEqual(panelBox.y + panelBox.height + 1);
    await page.screenshot({ path: info.outputPath(`recovery-notice-${viewport.name}.png`), animations: 'disabled' });

    await page.getByRole('button', { name: 'Restore local draft', exact: true }).click();
    await expect(page.getByRole('status').filter({ hasText: 'was restored' })).toBeVisible();
    await expect(footer).toBeInViewport({ ratio: 1 });
    const appliedHitTarget = await footer.getByRole('button', { name: 'Save', exact: true }).evaluate((button) => {
      const box = button.getBoundingClientRect();
      const hit = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
      return hit === button || button.contains(hit);
    });
    expect(appliedHitTarget, 'the restored-draft Save button is unobscured').toBe(true);

    await footer.getByRole('button', { name: 'Save', exact: true }).click();
    await expect.poll(() => puts(f).length).toBe(1);
    expect(puts(f)[0].body).toMatchObject({
      title: 'Recovered chapter title',
      content: recoveredContent,
      base_updated_at: token0,
    });
    await expect(page.getByText('Compare versions', { exact: true })).toHaveCount(0);
    await expect(page.getByRole('status').filter({ hasText: 'was restored' })).toHaveCount(0);
    const [plainPanelBox, plainScrollBox, plainFooterBox] = await Promise.all([panel.boundingBox(), editorScroll.boundingBox(), footer.boundingBox()]);
    expect(plainPanelBox && plainScrollBox && plainFooterBox, 'the ordinary editor layout remains measurable').toBeTruthy();
    expect(plainScrollBox!.height, 'the ordinary manuscript keeps an internal scrolling viewport').toBeGreaterThan(80);
    expect(plainFooterBox!.y + plainFooterBox!.height, 'the ordinary footer stays inside the editor panel').toBeLessThanOrEqual(plainPanelBox!.y + plainPanelBox!.height + 1);
  });
}

test('file history restore confirmation opens above the history modal and completes the restore', async ({ page }) => {
  const f = await fixture(page);
  await openA(page);
  await page.getByRole('button', { name: 'Versions', exact: true }).click();
  const restoreButtons = page.getByRole('button', { name: 'Restore this version', exact: true });
  // Clean current v2 omits the redundant restore action; only older v1 offers restore.
  await expect(restoreButtons).toHaveCount(1);
  await restoreButtons.first().click();
  const confirmDialog = page.getByRole('dialog').filter({ hasText: 'Restore version 1?' });
  await expect(confirmDialog).toBeVisible();
  const confirm = confirmDialog.getByRole('button', { name: 'Restore', exact: true });
  const hit = await confirm.evaluate(el => {
    const box = el.getBoundingClientRect();
    const top = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
    return { onTop: !!top && (top === el || el.contains(top)), top: top?.outerHTML.slice(0, 200) ?? null };
  });
  f.observations.confirmHitTarget = hit;
  expect(hit.onTop, `confirm button must be the top element at its centre, got ${hit.top}`).toBe(true);
  await confirm.click({ timeout: 3000 });
  await expect.poll(() => f.requests.some(r => r.method === 'POST' && r.path === '/api/v1/files/A/versions/1/rollback')).toBe(true);
  await expect(confirmDialog).toHaveCount(0);
  await expect(textarea(page)).toHaveValue('Restored v1 body');
});

for (const width of [390, 1440]) {
  test(`humanize flushes dirty edits before streaming via Agent and updates the editor directly (${width}px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const locale = width < 768 ? 'zh' : 'en';
    const original = '雨停后的第一天，沈砚回到旧灯铺。\n他先检查门口的灯，再把那封信放在桌上。';
    const dirtyDraft = `${original}\n掌柜给他倒了一碗热茶。`;
    const polished = dirtyDraft.replace('先检查门口的灯', '看了一眼门口的灯');
    const f = await fixture(page, original, locale);

    await page.route('**/api/v1/agent/stream', async route => {
      const body = JSON.parse(route.request().postData() || '{}') as Record<string, unknown>;
      f.requests.push({ method: 'POST', path: '/api/v1/agent/stream', body });
      f.files.A = { ...f.files.A, content: polished, updated_at: '2026-10-06T10:00:09.000Z' };
      const sse = [
        'event: session_started\ndata: {"session_id":"session-deai"}\n\n',
        'event: file_edit_start\ndata: {"file_id":"A","title":"Chapter Alpha","total_edits":1,"file_type":"draft"}\n\n',
        `event: file_edit_end\ndata: ${JSON.stringify({ file_id: 'A', edits_applied: 1, original_content: dirtyDraft, new_content: polished, file_type: 'draft', title: 'Chapter Alpha' })}\n\n`,
        'event: content\ndata: {"text":"已完成去AI味修改。"}\n\n',
        'event: done\ndata: {"session_id":"session-deai","file_mutated":true}\n\n',
      ].join('');
      return route.fulfill({ status: 200, contentType: 'text/event-stream', body: sse });
    });

    await page.goto(`/project/${projectA}?file=A`);
    if (width < 768) await page.locator('#editor-tab').click();
    await expect(textarea(page)).toHaveValue(original);

    // Edit locally so the draft is dirty before clicking 去AI味 / Humanize.
    await textarea(page).fill(dirtyDraft);
    await page.getByRole('button', { name: humanizeLabel[locale], exact: true }).click();

    await expect.poll(() => f.requests.filter(r => r.path === '/api/v1/agent/stream').length).toBe(1);
    const putIdx = f.requests.findIndex(r => r.method === 'PUT' && r.path === '/api/v1/files/A');
    const streamIdx = f.requests.findIndex(r => r.method === 'POST' && r.path === '/api/v1/agent/stream');
    expect(putIdx).toBeGreaterThanOrEqual(0);
    expect(putIdx).toBeLessThan(streamIdx);
    expect(f.requests[streamIdx].body).toMatchObject({
      project_id: projectA,
      ui_action: 'natural_polish',
      metadata: { current_file_id: 'A', entry: 'editor_natural_polish' },
    });

    if (width < 768) {
      await expect(page.locator('#chat-tab')).toHaveAttribute('aria-selected', 'true');
      await page.locator('#editor-tab').click();
    }
    await expect(textarea(page)).toHaveValue(polished);
    expect(f.requests.filter(r => r.path.includes('natural-polish'))).toHaveLength(0);
  });
}

test('humanize aborts without starting Agent stream when dirty-draft flush hits 409 conflict', async ({ page }) => {
  const f = await fixture(page, 'A local story.');
  f.conflict = true;
  await openA(page);
  await textarea(page).fill('A local edited story.');
  await page.getByRole('button', { name: humanizeLabel.en, exact: true }).click();

  await expect.poll(() => puts(f).length).toBe(1);
  await expect(page.getByText('This file changed elsewhere. Your text is safe.', { exact: false })).toBeVisible();
  await expect(page.getByRole('button', { name: /^(Apply changes|Finish review)$/ })).toBeVisible();
  expect(f.requests.filter(r => r.path === '/api/v1/agent/stream')).toHaveLength(0);
});

test('narrow mobile panels retain actual textarea and responsive breakpoint transition preserves mounts', async ({ page }) => {
  const f = await fixture(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await openA(page);
  await page.locator('#editor-tab').click();
  await textarea(page).evaluate(el => el.setAttribute('data-fixture-identity', 'original'));
  await page.getByTestId('chat-input').evaluate(el => el.setAttribute('data-fixture-chat-identity', 'original'));
  await textarea(page).fill('Mobile local draft');
  await page.locator('#chat-tab').click();
  await page.getByTestId('chat-input').fill('Mobile chat draft');
  await page.locator('#editor-tab').click();
  await expect(textarea(page)).toHaveAttribute('data-fixture-identity', 'original');
  await expect(textarea(page)).toHaveValue('Mobile local draft');
  const buttons = await page.getByRole('button', { name: 'Save', exact: true }).boundingBox();
  f.observations.mobileSaveGeometry = buttons;
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect.poll(() => puts(f).length).toBe(1);
  await expect(page.getByText('Saved just now', { exact: true })).toBeVisible();
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(textarea(page)).toHaveAttribute('data-fixture-identity', 'original');
  await expect(textarea(page)).toHaveValue('Mobile local draft');
  await expect(page.getByTestId('chat-input')).toHaveAttribute('data-fixture-chat-identity', 'original');
  await expect(page.getByTestId('chat-input')).toHaveValue('Mobile chat draft');
  f.observations.mobileRetainedNode = true;
  f.observations.responsiveRetainedNode = true;
});

test('short empty editor keeps start actions and search shortcut hint reachable', async ({ page }) => {
  const f = await fixture(page);
  await page.setViewportSize({ width: 1024, height: 480 });
  await page.goto(`/project/${projectA}`);
  await page.getByRole('button', { name: 'More options', exact: true }).click();
  const heading = page.getByRole('heading', { name: 'Start writing', exact: true });
  await expect(heading).toBeVisible();
  const headingInitial = await heading.boundingBox();
  expect(headingInitial!.y).toBeGreaterThanOrEqual(48);
  const search = page.getByTestId('editor-panel').getByText('Search files', { exact: true });
  await search.scrollIntoViewIfNeeded();
  const box = await search.boundingBox();
  expect(box!.y + box!.height).toBeLessThanOrEqual(480);
  f.observations = { headingInitial, headingAfterHintScroll: await heading.boundingBox(), search: box };
});

for (const size of [1000, 10000, 100000]) {
  test(`actual renderer performance ${size} bilingual characters`, async ({ page }) => {
    const seed = '你好 story world。\n\n';
    const content = seed.repeat(Math.ceil(size / seed.length)).slice(0, size);
    const f = await fixture(page, content);
    await openA(page);
    const input = textarea(page);
    await expect(input).toHaveValue(content);
    await expect(page.getByText(`Words ${wordCount(content)}`, { exact: true })).toBeVisible();
    const before = { editorNodes: await input.evaluate(el => el.closest('[data-testid=editor-panel]')!.querySelectorAll('*').length), actualWordFooter: await page.getByText(`Words ${wordCount(content)}`, { exact: true }).textContent(), actualParagraphFooter: await page.getByText(`Paragraphs ${content.split(/\n\n+/).filter(Boolean).length}`, { exact: true }).textContent(), nodes: await page.locator('*').count(), textareas: await page.locator('textarea').count(), requests: f.requests.length, words: wordCount(content), paragraphs: content.split(/\n\n+/).filter(Boolean).length };
    await input.click();
    await input.evaluate(el => { const input = el as HTMLTextAreaElement; input.setSelectionRange(input.value.length, input.value.length); });
    const samples = [];
    for (let i = 0; i < 5; i++) {
      await input.evaluate(el => {
        const w = window as Window & { editorFrame?: Promise<number> };
        w.editorFrame = new Promise(resolve => el.addEventListener('input', () => {
          const start = performance.now();
          requestAnimationFrame(() => resolve(performance.now() - start));
        }, { once: true }));
      });
      await page.keyboard.type('x');
      samples.push(await page.evaluate(() => (window as Window & { editorFrame?: Promise<number> }).editorFrame));
    }
    await expect(input).toHaveValue(content + 'xxxxx');
    await expect(page.getByText(`Words ${wordCount(content + 'xxxxx')}`, { exact: true })).toBeVisible();
    const after = { editorNodes: await input.evaluate(el => el.closest('[data-testid=editor-panel]')!.querySelectorAll('*').length), actualWordFooter: await page.getByText(`Words ${wordCount(content + 'xxxxx')}`, { exact: true }).textContent(), nodes: await page.locator('*').count(), textareas: await page.locator('textarea').count(), requests: f.requests.length, words: wordCount(content + 'xxxxx') };
    f.observations = { size, before, after, inputEventToNextFrameMs: samples, viewport: page.viewportSize() };
    expect(puts(f)).toHaveLength(0);
  });
}

for (const departure of [false, true]) {
  test(`@watch final unmount rename must preserve replacement B selection (${departure ? 'project departure' : 'same project'})`, async ({ page }) => {
    const f = await fixture(page);
    await openA(page);
    await titleInput(page).fill('Late rename Alpha');
    await textarea(page).fill('Final old A draft');
    f.defer = true;
    // Unmount SimpleEditor via SPA navigation to projectB (responsive resize
    // intentionally keeps Editor/Chat mounted across breakpoints).
    await page.getByRole('button', { name: responsiveProjects[0].name, exact: true }).click();
    await page.getByText(responsiveProjects[1].name, { exact: true }).click();
    await expect(page).toHaveURL(new RegExp(`/project/${projectB}$`));
    await expect.poll(() => puts(f).length).toBe(1);
    expect(puts(f)[0].body).toMatchObject({ title: 'Late rename Alpha', content: 'Final old A draft', base_updated_at: token0 });
    if (!departure) {
      await page.getByRole('button', { name: responsiveProjects[1].name, exact: true }).click();
      await page.getByText(responsiveProjects[0].name, { exact: true }).click();
      await expect(page).toHaveURL(new RegExp(`/project/${projectA}$`));
    }
    await selectFile(page, departure ? 'Chapter Gamma' : 'Chapter Beta');
    await expect(titleInput(page)).toHaveValue(departure ? 'Chapter Gamma' : 'Chapter Beta');
    f.observations.beforeOldCompletion = await titleInput(page).inputValue();
    f.release();
    await expect.poll(() => f.files.A.title).toBe('Late rename Alpha');
    await page.waitForTimeout(500); // allow the completed request's shared callbacks and resulting loader
    f.observations.afterOldCompletion = await titleInput(page).inputValue();
    f.observations.originalWriteCommitted = true;
    await expect(titleInput(page), 'Original A write may commit; replacement selection must remain B/C').toHaveValue(departure ? 'Chapter Gamma' : 'Chapter Beta');
  });
}


test('@watch mobile project menu item must accept ordinary pointer input', async ({ page }) => {
  const f = await fixture(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await openA(page);
  await page.locator('#editor-tab').click();
  await page.getByRole('button', { name: responsiveProjects[0].name, exact: true }).click();
  const choice = page.getByText(responsiveProjects[1].name, { exact: true });
  await expect(choice).toBeVisible();
  f.observations.stylesAtMenuOpen = await layoutStyles(page);
  f.observations.menuChoice = await choice.boundingBox();
  f.observations.hitTarget = await choice.evaluate(el => {
    const box = el.getBoundingClientRect();
    return document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2)?.outerHTML.slice(0, 300);
  });
  await choice.click({ timeout: 3000 });
  await expect(page).toHaveURL(new RegExp(`/project/${projectB}$`));
});

test('@watch final unmount 409 keeps the old A draft while replacement B is selected', async ({ page }) => {
  const f = await fixture(page);
  await openA(page);
  await textarea(page).fill('Final old A draft');
  f.defer = true;
  f.conflict = true;
  // Unmount SimpleEditor via SPA project switch and return to projectA before A's PUT resolves.
  await page.getByRole('button', { name: responsiveProjects[0].name, exact: true }).click();
  await page.getByText(responsiveProjects[1].name, { exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/project/${projectB}$`));
  await expect.poll(() => puts(f).length).toBe(1);
  await page.getByRole('button', { name: responsiveProjects[1].name, exact: true }).click();
  await page.getByText(responsiveProjects[0].name, { exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/project/${projectA}$`));
  await selectFile(page, 'Chapter Beta');
  await expect(titleInput(page)).toHaveValue('Chapter Beta');
  f.observations.beforeOldCompletion = await titleInput(page).inputValue();
  f.release();
  await expect(page.getByText('This file changed elsewhere. Your text is safe.', { exact: false })).toBeVisible();
  await expect(titleInput(page)).toHaveValue('Chapter Beta');
  const reviewButton = page.getByRole('button', { name: /^(Apply changes|Finish review)$/ });
  expect(await reviewButton.count()).toBe(0);
  f.observations.afterOldCompletion = await titleInput(page).inputValue();
  await selectFile(page, 'Chapter Alpha');
  // The editor that sent the save is gone, so no comparison opens for it; the
  // failed leave-save kept the draft locally and reopening A offers it again.
  await expect(textarea(page)).toHaveValue('Final old A draft');
  await expect(page.getByText(/Your unsaved work from last time was restored|已恢复你上次没保存的内容/)).toBeVisible();
  f.observations.oldDraftRestoredWhenReturningToA = true;
  f.observations.originalWriteCommitted = false;
  expect(f.files.A.content).toBe('你好 world\n\n第二段 story');
});


test('@watch dirty narrow editor Save control must fit the visible viewport', async ({ page }) => {
  const f = await fixture(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await openA(page);
  await page.locator('#editor-tab').click();
  await textarea(page).fill('Mobile local draft');
  await expect(page.getByText('Unsaved', { exact: true })).toBeVisible();
  const box = await page.getByRole('button', { name: 'Save', exact: true }).boundingBox();
  f.observations = { save: box, viewport: page.viewportSize(), dirtyStatusVisible: true, stylesWhileDirty: await layoutStyles(page) };
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.x + box!.width, 'The whole Save control should fit the 390px viewport while dirty').toBeLessThanOrEqual(390);
});


async function footerGeometry(page: Page, saveLabel: string) {
  return page.getByRole('button', { name: saveLabel, exact: true }).evaluate(save => {
    const footer = save.parentElement!.parentElement!;
    const actions = save.parentElement!;
    const box = (el: Element) => { const b = el.getBoundingClientRect(); return { x: b.x, y: b.y, width: b.width, height: b.height, bottom: b.bottom, right: b.right }; };
    const nav = document.querySelector('[data-testid="bottom-tabs"]');
    const scroll = document.querySelector('[data-editor-scroll-container="true"]')!;
    return { footer: { ...box(footer), scrollWidth: footer.scrollWidth, clientWidth: footer.clientWidth }, actions: { ...box(actions), scrollWidth: actions.scrollWidth, clientWidth: actions.clientWidth }, controls: Array.from(footer.querySelectorAll('button')).filter(el => getComputedStyle(el).display !== 'none').map(el => ({ label: el.textContent!.trim(), disabled: el.disabled, ...box(el) })), navTop: nav?.getBoundingClientRect().y, scroll: { clientHeight: scroll.clientHeight, scrollHeight: scroll.scrollHeight, scrollTop: scroll.scrollTop } };
  });
}
async function checkFooter(page: Page, f: Fixture, label: string, stage: string, desktop = false) {
  const geometry = await footerGeometry(page, label);
  f.observations[stage] = geometry;
  expect.soft(geometry.footer.scrollWidth, `${stage}: footer must not overflow`).toBeLessThanOrEqual(geometry.footer.clientWidth);
  expect.soft(geometry.actions.scrollWidth, `${stage}: actions must not overflow`).toBeLessThanOrEqual(geometry.actions.clientWidth);
  for (const control of geometry.controls) {
    expect.soft(control.x, `${stage}: ${control.label} left`).toBeGreaterThanOrEqual(0);
    expect.soft(control.right, `${stage}: ${control.label} right`).toBeLessThanOrEqual(page.viewportSize()!.width);
  }
  if (geometry.navTop !== undefined) expect.soft(geometry.footer.bottom).toBeLessThanOrEqual(geometry.navTop);
  if (desktop) {
    const centers = geometry.controls.map(c => c.y + c.height / 2);
    expect.soft(Math.max(...centers) - Math.min(...centers), 'Desktop footer keeps one visual row').toBeLessThanOrEqual(1);
  }
}

test.describe('footer locale and viewport matrix', () => {
  test.use({ hasTouch: true });
  for (const width of [320, 390, 1440]) {
    for (const locale of ['en', 'zh'] as const) {
      test(`footer ${locale} ${width}: dirty saving saved selection and scroll`, async ({ page, browserName }) => {
        const labels = locale === 'en' ? { save: 'Save', dirty: 'Unsaved', saving: "Saving…", saved: 'Saved just now', title: "Enter title", humanize: humanizeLabel.en, humanizeSelection: humanizeSelectionLabel.en, zoom: 'Reset zoom' } : { save: '保存', dirty: '未保存', saving: "保存中…", saved: '刚刚保存', title: "请输入标题", humanize: humanizeLabel.zh, humanizeSelection: humanizeSelectionLabel.zh, zoom: '重置缩放' };
        const content = '你好 story text。\n\n'.repeat(80);
        const f = await fixture(page, content, locale);
        await page.setViewportSize({ width, height: width === 1440 ? 900 : 844 });
        await page.goto(`/project/${projectA}?file=A`);
        await expect(page.getByPlaceholder(labels.title)).toHaveValue('Chapter Alpha');
        if (width < 768) await page.locator('#editor-tab').click();
        const input = textarea(page);
        const saveButton = page.getByRole('button', { name: labels.save, exact: true });
        const humanize = page.getByRole('button', { name: labels.humanize, exact: true });
        const humanizeSelection = page.getByRole('button', { name: labels.humanizeSelection, exact: true });
        await expect(saveButton).toBeDisabled(); await expect(humanize).toBeEnabled();
        await checkFooter(page, f, labels.save, 'initial', width === 1440);
        const draft = content + 'additional local draft';
        await input.fill(draft);
        await expect(page.getByText(labels.dirty, { exact: true })).toBeVisible();
        await expect(saveButton).toBeEnabled();
        await checkFooter(page, f, labels.save, 'dirty', width === 1440);
        f.defer = true;
        await saveButton.click();
        await expect.poll(() => puts(f).length).toBe(1);
        expect(puts(f)[0].body).toMatchObject({ content: draft, base_updated_at: token0 });
        await expect(page.getByText(labels.saving, { exact: true })).toBeVisible();
        await expect(saveButton).toBeDisabled();
        await checkFooter(page, f, labels.save, 'saving', width === 1440);
        f.release();
        await expect(page.getByText(labels.saved, { exact: true })).toBeVisible();
        await expect(saveButton).toBeDisabled();
        await checkFooter(page, f, labels.save, 'saved', width === 1440);
        const scroll = page.locator('[data-editor-scroll-container="true"]');
        await scroll.hover(); await page.mouse.wheel(0, 300);
        await expect.poll(() => scroll.evaluate(el => el.scrollTop)).toBeGreaterThan(0);
        expect(await scroll.evaluate(el => el.scrollHeight > el.clientHeight)).toBe(true);
        f.observations.verticalScroll = await scroll.evaluate(el => ({ top: el.scrollTop, height: el.scrollHeight, client: el.clientHeight }));
        await input.click(); await input.press('ControlOrMeta+a');
        await expect(humanizeSelection).toBeEnabled();
        await checkFooter(page, f, labels.save, 'selected', width === 1440);
        await input.press('ArrowRight'); await expect(humanize).toBeEnabled();
        if (browserName === 'chromium') {
          await test.step('Chromium browser-level pinch zoom and reset', async () => {
            // Playwright exposes browser-level emulated pinch through CDP only.
            const area = await scroll.boundingBox();
            const session = await page.context().newCDPSession(page);
            try {
              // Keep both final coordinates within the outer panel's 50px swipe threshold.
              await session.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ id: 0, x: area!.x + 80, y: area!.y + 80 }, { id: 1, x: area!.x + 100, y: area!.y + 80 }] });
              await session.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ id: 0, x: area!.x + 70, y: area!.y + 80 }, { id: 1, x: area!.x + 110, y: area!.y + 80 }] });
              await session.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
            } finally { await session.detach(); }
            const reset = page.getByTitle(labels.zoom, { exact: true });
            await expect(reset).toBeVisible();
            await checkFooter(page, f, labels.save, 'zoomed', width === 1440);
            await reset.click(); await expect(reset).toHaveCount(0);
            await checkFooter(page, f, labels.save, 'reset', width === 1440);
          });
        } else {
          test.info().annotations.push({
            type: 'coverage',
            description: 'Firefox verifies footer save, selection and scroll; CDP pinch zoom is verified in Chromium only.',
          });
        }
        expect(puts(f)).toHaveLength(1);
        expect(f.requests.filter(r => r.path.endsWith('natural-polish'))).toHaveLength(0);
      });
    }
  }
});
