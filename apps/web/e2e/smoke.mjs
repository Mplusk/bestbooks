import { chromium, expect } from '@playwright/test';
import { spawn } from 'node:child_process';
import { mkdir, mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { createServer } from 'node:net';

const dir = await mkdtemp(join(tmpdir(), 'bookfactory-e2e-'));
const sink = join(dir, 'mail.txt');
const python =
  process.platform === 'win32'
    ? resolve('../api/.venv/Scripts/python.exe')
    : resolve('../api/.venv/bin/python');
async function freePort() {
  return await new Promise((ok, fail) => {
    const s = createServer();
    s.once('error', fail);
    s.listen(0, '127.0.0.1', () => {
      const p = s.address().port;
      s.close(() => ok(p));
    });
  });
}
const apiPort = await freePort(),
  webPort = await freePort(),
  origin = `http://localhost:${webPort}`;
const env = {
  ...process.env,
  PUBLIC_URL: origin,
  APP_SECRET: 'test-secret-not-for-production',
  DATABASE_URL: `sqlite:///${join(dir, 'test.db').replaceAll('\\', '/')}`,
  BOOKFACTORY_TEST_MAIL_SINK: sink,
  BOOKFACTORY_TEST_API_PORT: String(apiPort),
  BOOKFACTORY_TEST_PROXY: `http://127.0.0.1:${apiPort}`,
  BLOB_DIR: join(dir, 'blobs'),
};
const server = spawn(python, ['e2e/test_server.py'], { env, stdio: 'inherit' });
const vite = spawn(
  process.execPath,
  ['node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', String(webPort), '--strictPort'],
  { env, stdio: 'inherit' },
);
let browser;
try {
  for (let i = 0; i < 80; i++) {
    try {
      const r = await fetch(`${origin}/api/v1/auth/me`);
      if (r.status === 401) break;
    } catch {}
    await delay(250);
    if (i === 79) throw new Error('test server did not start');
  }
  browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  async function capture(name, heading) {
    const output = process.env.BOOKFACTORY_E2E_SCREENSHOTS;
    if (!output) return;
    await mkdir(output, { recursive: true });
    for (const width of [1440, 768, 390]) {
      await page.setViewportSize({ width, height: 900 });
      if (heading) await heading.evaluate((node) => node.scrollIntoView({ block: 'start' }));
      else await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: join(output, `${name}-${width}.png`) });
    }
    await page.setViewportSize({ width: 1440, height: 900 });
  }
  await page.goto(origin);
  await page.getByLabel('Электронная почта').waitFor();
  await page.keyboard.press('Tab');
  await expect(page.getByLabel('Электронная почта')).toBeFocused();
  if (
    (await page.getByLabel('Электронная почта').evaluate((el) => getComputedStyle(el).outlineStyle)) ===
    'none'
  )
    throw new Error('Нет видимого фокуса поля входа');
  const contrast = await page.locator('.login-form > .muted').evaluate((el) => {
    const rgb = getComputedStyle(el)
      .color.match(/\d+/g)
      .slice(0, 3)
      .map(Number)
      .map((v) => {
        v /= 255;
        return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
      });
    return 1.05 / (0.05 + 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]);
  });
  if (contrast < 4.5) throw new Error(`Недостаточный контраст текста входа: ${contrast.toFixed(2)}`);
  await page.keyboard.insertText('maksim@kuchermg.ru');
  await page.keyboard.press('Tab');
  await expect(page.getByRole('button', { name: 'Получить ссылку для входа' })).toBeFocused();
  await page.keyboard.press('Enter');
  await page.getByText('Проверьте почту').waitFor();
  let token;
  for (let i = 0; i < 50; i++) {
    try {
      token = await readFile(sink, 'utf8');
      break;
    } catch {
      await delay(100);
    }
  }
  if (!token) throw new Error('test mail not delivered');
  await page.goto(origin + '/login#token=' + token);
  await page.getByRole('heading', { name: 'Библиотека' }).waitFor();
  async function tabTo(locator) {
    await locator.waitFor({ state: 'visible' });
    for (let i = 0; i < 180; i++) {
      if (await locator.evaluate((el) => el === document.activeElement)) return;
      await page.keyboard.press('Tab');
    }
    throw new Error(
      'Элемент недоступен с клавиатуры: ' + (await locator.evaluate((el) => el.outerHTML.slice(0, 200))),
    );
  }
  async function activate(locator) {
    await tabTo(locator);
    await page.keyboard.press('Enter');
  }
  await activate(page.getByRole('button', { name: 'Создать проект' }));
  await tabTo(page.getByLabel('Название', { exact: true }));
  await page.keyboard.insertText('Песок и море');
  await tabTo(page.getByLabel('Идея или мир'));
  await page.keyboard.insertText('История о маяке и пропавшей карте.');
  await activate(page.getByRole('button', { name: 'Далее' }));
  await tabTo(page.getByLabel('Жанр', { exact: true }));
  await page.keyboard.insertText('Приключение');
  await activate(page.getByRole('button', { name: 'Далее' }));
  await activate(page.getByRole('button', { name: 'Далее' }));
  await activate(page.getByRole('button', { name: 'Далее' }));
  await activate(page.getByRole('button', { name: 'Создать проект', exact: true }).last());
  await page.getByRole('heading', { name: 'Песок и море' }).waitFor();
  await tabTo(page.getByPlaceholder('Название книги'));
  await page.keyboard.insertText('Первая книга');
  await activate(page.getByRole('button', { name: 'Добавить книгу' }));
  await page.getByRole('button', { name: /Первая книга/ }).waitFor();
  await tabTo(page.getByPlaceholder('Название сцены'));
  await page.keyboard.insertText('Начало');
  let scenePostStatus = 'ответ не получен';
  try {
    const [response] = await Promise.all([
      page.waitForResponse((r) => r.request().method() === 'POST' &&
        /\/books\/[^/]+\/scenes\/?$/.test(new URL(r.url()).pathname), { timeout: 30000 }),
      activate(page.getByRole('button', { name: 'Добавить сцену' })),
    ]);
    scenePostStatus = String(response.status());
    if (response.status() !== 201) throw new Error('Создание сцены вернуло неожиданный статус');
    await page.getByRole('link', { name: /Начало/ }).waitFor({ state: 'visible', timeout: 30000 });
  } catch (error) {
    // Whitelist structural facts only: never print page text, input values,
    // tokens, response bodies, cookies, or provider credentials to CI logs.
    const structure = await page.evaluate(() => {
      const panel = [...document.querySelectorAll('section.panel')].find((item) =>
        [...item.querySelectorAll('h2')].some((heading) => heading.textContent?.trim() === 'Сцены'));
      const input = panel?.querySelector('input[placeholder="Название сцены"]');
      const submit = panel?.querySelector('button[type="submit"]');
      return {
        scenePanelPresent: Boolean(panel),
        sceneRows: panel?.querySelectorAll('a.scene-row').length ?? 0,
        inputPresent: Boolean(input),
        inputValid: input instanceof HTMLInputElement ? input.validity.valid : null,
        inputHasValue: input instanceof HTMLInputElement ? Boolean(input.value) : null,
        submitPresent: Boolean(submit),
        submitDisabled: submit instanceof HTMLButtonElement ? submit.disabled : null,
        alerts: panel?.querySelectorAll('[role="alert"]').length ?? 0,
        activeTag: document.activeElement?.tagName ?? null,
      };
    }).catch(() => ({ unavailable: true }));
    const kind = error instanceof Error ? error.name : 'UnknownError';
    throw new Error(`Создание сцены не завершилось: POST ${scenePostStatus}; DOM ${JSON.stringify(structure)}; ${kind}`);
  }
  await activate(page.getByRole('link', { name: /Начало/ }));
  await tabTo(page.getByLabel('Текст сцены'));
  const keyboardSave = page.waitForResponse(
    (r) => r.request().method() === 'PUT' && r.url().includes('/scenes/') && r.status() === 200,
  );
  await page.keyboard.insertText('Над заливом поднялся ветер.');
  await keyboardSave;
  await expect(page.getByRole('button', { name: 'Проверить сцену' })).toBeEnabled();
  await activate(page.getByRole('button', { name: 'Проверить сцену' }));
  await page.getByText('Проверка: Недостаточно данных').waitFor();
  await page.getByLabel('Текст сцены').press('ControlOrMeta+a');
  await page.getByRole('button', { name: 'Полужирный' }).click();
  await page.getByText('Сохранено', { exact: false }).waitFor();
  await page.reload();
  await page.getByText('Над заливом поднялся ветер.').waitFor();
  if (!(await page.locator('.prose-editor strong').count())) throw new Error('Форматирование не сохранилось');
  const second = await page.context().newPage();
  await second.goto(page.url());
  await second.getByLabel('Текст сцены').waitFor();
  let savedOther = second.waitForResponse(
    (r) => r.request().method() === 'PUT' && r.url().includes('/scenes/') && r.status() === 200,
  );
  await second.getByLabel('Текст сцены').fill('Версия второй вкладки.');
  await savedOther;
  await page.getByLabel('Текст сцены').fill('Моя отдельная версия.');
  await page.getByRole('heading', { name: 'Конфликт версий' }).waitFor();
  await expect(page.getByLabel('Различия версий')).toContainText('Моя отдельная версия.');
  await expect(page.getByLabel('Различия версий')).toContainText('Версия второй вкладки.');
  await page.getByRole('button', { name: 'Сохранить мой текст в отдельной ветке' }).click();
  await page.getByText('Ваша версия сохранена в отдельной ветке.').waitFor();
  page.once('dialog', (d) => void d.accept());
  await page.getByRole('button', { name: 'Загрузить последнюю версию' }).click();
  await expect(page.getByLabel('Текст сцены')).toHaveText('Версия второй вкладки.');
  savedOther = page.waitForResponse(
    (r) => r.request().method() === 'PUT' && r.url().includes('/scenes/') && r.status() === 200,
  );
  await page.getByLabel('Текст сцены').fill('Над заливом поднялся ветер.');
  await savedOther;
  await second.close();
  await page.getByLabel('Текст сцены').press('ControlOrMeta+a');
  await page.getByRole('button', { name: 'Защитить выделенный фрагмент' }).click();
  await page.getByText('Фрагмент защищён.').waitFor();
  await page.getByRole('button', { name: 'Проверить сцену' }).click();
  await page.getByText('Проверка: Недостаточно данных').waitFor();
  if (await page.getByRole('button', { name: 'Принять сцену' }).isEnabled())
    throw new Error('Неполная проверка не должна разрешать принятие');
  await page.getByRole('link', { name: 'К проекту' }).click();
  const projectUrl = page.url();
  const progress = page.getByRole('region', { name: 'Работа над книгой' });
  await expect(progress.getByText('Начало', { exact: true })).toBeVisible();
  await expect(progress.getByText('Книга ещё не готова к выпуску')).toBeVisible();
  const taskPosts = [];
  const trackTaskPost = request => {
    if (request.method() === 'POST' && /\/api\/v1\/jobs(?:\?|$)/.test(request.url())) taskPosts.push(request.url());
  };
  page.on('request', trackTaskPost);
  await progress.getByRole('link', { name: 'Перейти к проверке' }).click();
  const taskForm = page.getByRole('heading', { name: 'Запустить задачу' }).locator('..').locator('form');
  await expect(taskForm.locator('select').nth(3)).toHaveValue('review');
  await expect(taskForm.locator('select').nth(2)).toHaveValue(/.+/);
  await expect(taskForm.locator('select').nth(2).locator('option:checked')).toHaveText('Начало');
  const taskHeading = page.getByRole('heading', { name: 'Запустить задачу' });
  const runsProgress = page.getByRole('region', { name: 'Работа над книгой' });
  await expect(runsProgress.getByText('Начало', { exact: true })).toBeVisible();
  await expect(taskHeading).toBeInViewport();
  await expect(taskHeading).toBeFocused();
  await taskForm.locator('select').nth(3).selectOption('write');
  await taskForm.locator('select').nth(2).selectOption('');
  await runsProgress.getByRole('link', { name: 'Перейти к проверке' }).click();
  await expect(taskForm.locator('select').nth(3)).toHaveValue('review');
  await expect(taskForm.locator('select').nth(2).locator('option:checked')).toHaveText('Начало');
  await expect(taskHeading).toBeInViewport();
  await expect(taskHeading).toBeFocused();
  await page.setViewportSize({ width: 390, height: 844 });
  await runsProgress.getByRole('link', { name: 'Перейти к проверке' }).click();
  await expect(taskHeading).toBeInViewport();
  await expect(taskHeading).toBeFocused();
  await expect(taskForm.locator('select').nth(2).locator('option:checked')).toHaveText('Начало');
  expect(taskPosts).toEqual([]);
  // Synthetic review: clicking a board card must open the selected result and explain what remains.
  const scope = new URL(page.url()).searchParams;
  const syntheticProject = scope.get('project');
  const syntheticBook = scope.get('book');
  const syntheticScene = scope.get('scene');
  let detailReads = 0;
  let qualityRequired = false;
  const progressPattern = /\/api\/v1\/projects\/[^/]+\/books\/[^/]+\/progress$/;
  const jobPattern = /\/api\/v1\/jobs\/synthetic-review$/;
  const taskListPattern = /\/api\/v1\/jobs\?project_id=[^&]+$/;
  await page.route(progressPattern, (route) => route.fulfill({ json: {
    project_id: syntheticProject, book_id: syntheticBook, book_title: 'Первая книга', readiness: 'BLOCKED',
    blockers: ['Осталась одна сцена на проверке.'], limitations: [], chapters: [], audit_current: false,
    scenes: [{ scene_id: syntheticScene, title: 'Начало', ...(qualityRequired
      ? { column: 'needs_check', reason: 'Нужна литературная оценка.', check_kind: 'quality' }
      : { column: 'action', reason: 'Остались вопросы к канону сцены.', run_id: 'synthetic-review', run_status: 'paused_review' }) }],
  } }));
  const syntheticJob = () => ({
    id: 'synthetic-review', project_id: syntheticProject, scene_id: syntheticScene,
    scene_title: 'Начало', kind: 'review', status: 'paused_review', stage: 'done',
    created_at: '2026-01-01T00:00:00Z', error: null,
    routing_snapshot: { sequence: ['continuity_reviewer'], bindings: {
      continuity_reviewer: { provider: 'openai', model: 'writer-test-alias', resolved_model: 'writer-test-version' },
    } },
    steps: [{ role: 'continuity_reviewer', status: 'succeeded', stage_index: 0,
      provider: 'openai', model: 'writer-test-alias', actual_model: 'writer-test-version', transport: 'test' },
    { role: 'final_validate', status: 'INCONCLUSIVE', output: {
      status: 'INCONCLUSIVE', coverage: { not_run: ['ambiguous_or_unknown_entity'] },
      issues: [{ severity: 'major', description: 'Неясно, кто оставил письмо.', quote: 'Письмо лежало у окна.' }],
    } }],
  });
  await page.route(jobPattern, async (route) => {
    detailReads++;
    if (detailReads === 2) await route.fulfill({ status: 503, json: { detail: 'Тестовый сбой обновления' } });
    else await route.fulfill({ json: syntheticJob() });
  });
  await page.route(taskListPattern, (route) => route.fulfill({ json: { items: [syntheticJob()] } }));
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(projectUrl);
  await expect(progress.getByRole('link', { name: 'Открыть задачу' })).toBeVisible();
  await capture('book-board');
  await progress.getByRole('link', { name: 'Открыть задачу' }).click();
  const detailHeading = page.getByRole('heading', { name: 'Результат задачи: Начало', exact: true });
  await expect(detailHeading).toBeFocused();
  await expect(detailHeading).toBeInViewport();
  await expect(page.getByRole('link', { name: 'К списку задач' })).toBeInViewport();
  await expect(page.getByRole('heading', { name: 'История запусков' })).toHaveCount(0);
  await expect(page.getByText('Проверка не завершена')).toBeVisible();
  await expect(page.getByText('Нужно уточнить, к каким карточкам мира относятся упоминания.')).toBeVisible();
  await expect(page.getByRole('region', { name: 'Что делать с задачей' }).getByText('Неясно, кто оставил письмо.')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Открыть сцену и её отчёты' })).toHaveAttribute('href', `/projects/${syntheticProject}/scenes/${syntheticScene}`);
  await expect(page.getByRole('link', { name: 'К доске книги' })).toHaveAttribute('href', new RegExp(`^/projects/${syntheticProject}\\?book=[^#]+#book-progress$`));
  await expect(page.getByText('Не удалось обновить задачу. Показаны последние полученные данные.')).toBeVisible({ timeout: 10000 });
  await expect(detailHeading).toBeInViewport();
  await expect(page.getByText('Проверка не завершена')).toBeVisible();
  await page.getByRole('button', { name: 'Загрузить задачу заново' }).click();
  await expect(page.getByText('Не удалось обновить задачу. Показаны последние полученные данные.')).toHaveCount(0);
  await capture('task-result');
  const modelTrace = page.getByRole('region', { name: 'Модели в задаче' });
  await modelTrace.locator('summary').click();
  await expect(modelTrace.getByText('Ожидаемая версия подтверждена')).toBeVisible();
  await expect(modelTrace.getByText('Тестовый транспорт')).toBeVisible();
  await capture('task-models', modelTrace.locator('summary'));
  await page.goBack();
  await expect(page.getByRole('region', { name: 'Работа над книгой' })).toBeVisible();
  await page.goForward();
  await expect(detailHeading).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await expect(detailHeading).toBeInViewport();
  await page.getByRole('link', { name: 'К списку задач' }).click();
  await expect(page.getByRole('heading', { name: 'История запусков' })).toBeVisible();
  const historyTask = page.getByRole('link', { name: /Проверка канона и стиля.*Начало/ });
  await expect(historyTask).toHaveAttribute('href', `/runs?project=${syntheticProject}&run=synthetic-review#task-details`);
  await historyTask.click();
  await expect(detailHeading).toBeInViewport();
  // The scene endpoint now supplies its book, even when the history URL does
  // not carry a book parameter. Verify the destination and actual navigation.
  const recoveredBoardLink = page.getByRole('link', { name: 'К доске книги' });
  await expect(recoveredBoardLink).toHaveAttribute('href', `/projects/${syntheticProject}?book=${syntheticBook}#book-progress`);
  await recoveredBoardLink.click();
  await expect(page).toHaveURL(new RegExp(`/projects/${syntheticProject}\\?book=${syntheticBook}#book-progress$`));
  await expect(page.getByRole('region', { name: 'Работа над книгой' })).toBeVisible();
  await page.goBack();
  await expect(detailHeading).toBeVisible();
  expect(taskPosts).toEqual([]);

  // A later response must not reopen an earlier view after the author navigates away.
  qualityRequired = true;
  await page.goto(projectUrl);
  await progress.getByRole('link', { name: 'К литературной оценке' }).click();
  await expect(taskForm.locator('select').nth(3)).toHaveValue('quality');
  await expect(taskForm.locator('select').nth(2)).toHaveValue(syntheticScene);
  const jobsEndpoint = /\/api\/v1\/jobs$/;
  let releaseLaunch;
  const launchOnDemand = new Promise((resolve) => { releaseLaunch = resolve; });
  await page.route(jobsEndpoint, async (route) => {
    if (route.request().method() !== 'POST') return route.fallback();
    await launchOnDemand;
    await route.fulfill({ status: 202, json: { ...syntheticJob(), id: 'synthetic-late', kind: 'quality', status: 'queued' } });
  });
  try {
    const submitted = page.waitForRequest((request) => request.method() === 'POST' && jobsEndpoint.test(request.url()));
    await taskForm.getByRole('button', { name: 'Запустить', exact: true }).click();
    expect((await submitted).postDataJSON().kind).toBe('quality');
    await historyTask.click();
    const selectedUrl = page.url();
    await expect(detailHeading).toBeInViewport();
    let launchReplied = false;
    const launchReply = page.waitForResponse((response) => {
      if (!jobsEndpoint.test(response.url()) || response.request().method() !== 'POST') return false;
      launchReplied = true;
      return true;
    });
    // RecentActivity stays mounted on the details screen and refetches once the POST is handled.
    const activityRefresh = page.waitForRequest((request) => launchReplied && jobsEndpoint.test(request.url()) && request.method() === 'GET');
    releaseLaunch();
    expect((await launchReply).status()).toBe(202);
    const refreshedActivity = await activityRefresh;
    expect((await refreshedActivity.response())?.ok()).toBe(true);
    await expect(page).toHaveURL(selectedUrl);
    await expect(detailHeading).toBeInViewport();
    expect(taskPosts).toHaveLength(1);
  } finally {
    releaseLaunch();
    await page.unroute(jobsEndpoint);
  }
  await page.unroute(progressPattern);
  await page.unroute(jobPattern);
  await page.unroute(taskListPattern);
  page.off('request', trackTaskPost);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(projectUrl);
  await page.getByRole('heading', { name: 'Песок и море' }).waitFor();
  const archiveEndpoint = /\/api\/v1\/projects\/[^/]+\/archive-export(?:\?.*)?$/;
  await page.route(archiveEndpoint, (route) => route.fulfill({ status: 409, json: {
    detail: 'Для переноса разбора замечаний нужен архив с доказательствами',
  } }));
  await page.getByRole('button', { name: 'Скачать архив проекта ↓' }).click();
  await expect(page.getByRole('alert')).toContainText('Включите «Сохранить историю замечаний');
  await page.unroute(archiveEndpoint);
  const archiveDownload = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Скачать архив проекта ↓' }).click();
  const archiveBytes = await readFile(await (await archiveDownload).path());
  await page.getByRole('button', { name: 'Сохранить TXT' }).click();
  await page.getByText('Черновой экспорт сохранён в архив файлов.').waitFor();
  const download = page.waitForEvent('download');
  await page.getByRole('link', { name: 'Скачать Первая книга.txt ↓' }).click();
  const exported = await download;
  const exportText = await readFile(await exported.path(), 'utf8');
  if (!exportText.includes('Над заливом поднялся ветер.'))
    throw new Error('Экспорт не содержит сохранённую сцену');
  await page.getByLabel('Загрузить текст для предварительного просмотра').setInputFiles({
    name: 'scene.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from('Новая сцена у маяка.'),
  });
  await page.getByRole('button', { name: 'Предпросмотр' }).click();
  await page.getByRole('link', { name: 'Скачать scene.txt ↓' }).waitFor();
  await page.getByRole('button', { name: 'Создать черновую сцену' }).click();
  await page.getByText('Текст импортирован как черновая сцена.').waitFor();
  await page.getByPlaceholder('Название книги').fill('Историческая книга');
  await page.getByRole('button', { name: 'Добавить книгу' }).click();
  await page.getByRole('button', { name: 'Историческая книга' }).click();
  await page.getByLabel('Загрузить текст для предварительного просмотра').setInputFiles({
    name: 'old-book.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from('Старая рукопись о маяке.'),
  });
  await page.getByRole('button', { name: 'Предпросмотр' }).click();
  await page.getByRole('button', { name: 'Создать черновую сцену' }).click();
  await page.getByText('Текст импортирован как черновая сцена.').waitFor();
  await page.getByLabel('Оригинал из архива').selectOption({ label: 'old-book.txt' });
  await page.getByRole('button', { name: 'Зафиксировать исходник' }).click();
  await page.getByText('Ожидает подтверждения').waitFor();
  page.once('dialog', (d) => void d.accept());
  await page.getByRole('button', { name: 'Подтвердить исходник' }).click();
  await page.getByText('Подтверждён автором · не проверен').waitFor();
  const secondBookLink = page.getByRole('region', { name: 'Работа над книгой' }).getByRole('link', { name: 'Перейти к проверке' }).first();
  await secondBookLink.waitFor();
  const targetParams = new URL(await secondBookLink.getAttribute('href'), page.url()).searchParams;
  const secondBook = targetParams.get('book');
  const secondScene = targetParams.get('scene');
  if (!secondBook || !secondScene) throw new Error('В ссылке доски отсутствует книга или сцена');
  const secondProjectUrl = page.url();
  await expect(page.getByRole('link', { name: 'Задачи ИИ', exact: true })).toHaveAttribute('href', `/runs?project=${targetParams.get('project')}&book=${secondBook}`);
  await secondBookLink.click();
  const secondTaskForm = page.getByRole('heading', { name: 'Запустить задачу' }).locator('..').locator('form');
  await expect(secondTaskForm.locator('select').nth(1)).toHaveValue(secondBook);
  await expect(secondTaskForm.locator('select').nth(1).locator('option:checked')).toHaveText('Историческая книга');
  await expect(secondTaskForm.locator('select').nth(2)).toHaveValue(secondScene);
  await expect(secondTaskForm.locator('select').nth(3)).toHaveValue('review');
  await expect(page.getByRole('heading', { name: 'Запустить задачу' })).toBeInViewport();
  await page.reload();
  await expect(secondTaskForm.locator('select').nth(1)).toHaveValue(secondBook);
  await expect(secondTaskForm.locator('select').nth(2)).toHaveValue(secondScene);
  await expect(secondTaskForm.locator('select').nth(3)).toHaveValue('review');
  await expect(page.getByRole('heading', { name: 'Запустить задачу' })).toBeInViewport();
  await expect(page.getByRole('heading', { name: 'Запустить задачу' })).toBeFocused();
  await page.goto(secondProjectUrl);
  await page.getByRole('button', { name: 'Первая книга' }).click();
  await page.getByRole('link', { name: 'План и стиль' }).click();
  await page
    .locator('form')
    .filter({ hasText: 'Сохранить черновик' })
    .getByLabel('Название')
    .fill('План первой книги');
  await page
    .locator('form')
    .filter({ hasText: 'Сохранить черновик' })
    .getByLabel('Содержание')
    .fill('Лина прибывает в порт и начинает расследование.');
  await page.getByRole('button', { name: 'Сохранить черновик' }).click();
  await page.getByText('План первой книги').waitFor();
  await page.getByRole('link', { name: 'К проекту' }).click();
  await page.getByRole('link', { name: 'Ветки' }).click();
  await page.getByLabel('Новая ветка').fill('Рабочий вариант');
  await page.getByRole('button', { name: 'Создать ветку' }).click();
  await page.getByRole('button', { name: 'Рабочий вариант' }).waitFor();
  await page.locator('select').nth(0).selectOption({ label: 'Первая книга' });
  await page.locator('select').nth(1).selectOption({ label: 'Начало' });
  const branchTab = await page.context().newPage();
  await branchTab.goto(page.url());
  await branchTab.getByRole('button', { name: 'Рабочий вариант' }).click();
  await branchTab.locator('select').nth(0).selectOption({ label: 'Первая книга' });
  await branchTab.locator('select').nth(1).selectOption({ label: 'Начало' });
  await branchTab.getByLabel('Текст варианта').fill('Вторая вкладка ветки.');
  await branchTab.getByRole('button', { name: 'Сохранить версию' }).click();
  await expect(branchTab.getByRole('button', { name: 'Сохранить версию' })).toBeDisabled();
  await page.getByLabel('Текст варианта').fill('Мой вариант ветки.');
  await page.getByRole('button', { name: 'Сохранить версию' }).click();
  await page.getByRole('heading', { name: 'Конфликт версий' }).waitFor();
  await expect(page.getByLabel('Различия версий')).toContainText('Вторая вкладка ветки.');
  await page.getByRole('button', { name: 'Сохранить мой текст в отдельной ветке' }).click();
  await page.getByText('Ваша версия сохранена в отдельной ветке.').waitFor();
  page.once('dialog', (d) => void d.accept());
  await page.getByRole('button', { name: 'Загрузить последнюю версию' }).click();
  await expect(page.getByLabel('Текст варианта')).toHaveText('Вторая вкладка ветки.');
  await branchTab.close();
  await page.getByLabel('Текст варианта').fill('Над заливом поднялся восточный ветер.');
  await page.getByRole('button', { name: 'Сохранить версию' }).click();
  await page.getByText('Изменённых сцен относительно исходного снимка: 1.').waitFor();
  await expect(page.getByRole('button', { name: 'Сохранить версию' })).toBeDisabled();
  await page.getByRole('link', { name: 'К проекту' }).click();
  await page.getByRole('link', { name: 'Главы', exact: true }).click();
  await page.getByRole('heading', { name: 'Главы и кампании' }).waitFor();
  await page.getByRole('heading', { name: 'Главы', exact: true }).locator('..').locator('select').first().selectOption({ label: 'Первая книга' });
  await page.getByLabel('Название новой главы').fill('Знакомство');
  await page.getByRole('button', { name: 'Создать главу' }).click();
  await page.getByRole('button', { name: /Знакомство/ }).click();
  await page.getByLabel('Добавить сцену').selectOption({ label: 'Начало' });
  await page.getByRole('button', { name: 'Проверить главу' }).click();
  await page.getByText('Аудит: Недостаточно данных').waitFor();
  await page.getByRole('checkbox', { name: 'Начало' }).check();
  await page.getByRole('button', { name: 'Начать последовательную работу' }).click();
  await page.getByText(/В очереди · обработано 0 из 1/).waitFor();
  await page.request.post(`http://127.0.0.1:${apiPort}/test/tick`);
  await page.getByText(/Приостановлена из-за ошибки модели · обработано 0 из 1/).waitFor({ timeout: 10000 });
  await page.getByRole('link', { name: 'К проекту' }).click();
  await page.getByRole('link', { name: 'Мир и хронология' }).click();
  await page.getByLabel('Имя или название').fill('Лина');
  await page.getByRole('button', { name: 'Добавить карточку' }).click();
  await page.getByText('Лина', { exact: true }).first().waitFor();
  await page.getByRole('link', { name: 'Задачи', exact: true }).click();
  const override = page
    .locator('details')
    .filter({ has: page.getByText('Модель для этого запуска', { exact: true }) });
  await override.locator('summary').click();
  await expect(override).toHaveAttribute('open', '');
  await override.getByLabel('Роль для запуска').selectOption('writer');
  await expect(page.getByRole('button', { name: 'Запустить', exact: true })).toBeDisabled();
  await override.getByLabel('Роль для запуска').selectOption('');
  await expect(page.getByRole('button', { name: 'Запустить', exact: true })).toBeEnabled();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByLabel('Открыть меню').click();
  await page.getByRole('link', { name: 'Библиотека' }).first().click();
  await page.getByRole('heading', { name: 'Библиотека' }).waitFor();
  await page.getByText('Импортировать архив проекта', { exact: true }).click();
  await page
    .getByLabel('Архив BookFactory')
    .setInputFiles({ name: 'project.zip', mimeType: 'application/zip', buffer: archiveBytes });
  await page.getByRole('button', { name: 'Импортировать архив' }).click();
  await page.getByRole('link', { name: 'Открыть «Песок и море» →' }).waitFor();
  for (const width of [320, 390, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 844 });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    if (overflow > 1) {
      const bad = await page.evaluate(() =>
        [...document.querySelectorAll('body *')]
          .filter((el) => el.getBoundingClientRect().right > innerWidth + 1)
          .slice(0, 8)
          .map((el) => `${el.tagName}.${el.className} ${Math.round(el.getBoundingClientRect().right)}`),
      );
      throw new Error(`Горизонтальное переполнение на ширине ${width}: ${overflow}px (${bad.join(', ')})`);
    }
  }
  await page.setViewportSize({ width: 390, height: 844 });
  if ((await page.locator('.sidebar').evaluate((el) => getComputedStyle(el).visibility)) !== 'hidden')
    throw new Error('Закрытое мобильное меню остаётся доступным фокусу');
  console.log(
    'E2E: вход, мастер, сцена, сохранение, импорт, экспорт, план, ветка, глава, безопасная остановка кампании и мобильная навигация прошли.',
  );
} finally {
  if (browser) await browser.close();
  server.kill();
  vite.kill();
  await delay(500);
  await rm(dir, { recursive: true, force: true });
}
