import { chromium, expect } from '@playwright/test';
import { spawn } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

const dir = await mkdtemp(join(tmpdir(), 'bookfactory-routing-'));
const sink = join(dir, 'mail.txt');
const python = process.platform === 'win32' ? resolve('../api/.venv/Scripts/python.exe') : resolve('../api/.venv/bin/python');

async function freePort() {
  return new Promise((ok, reject) => {
    const server = createServer();
    server.on('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const {port} = server.address();
      server.close(() => ok(port));
    });
  });
}

const apiPort = await freePort();
const webPort = await freePort();
const apiOrigin = `http://127.0.0.1:${apiPort}`;
const origin = `http://localhost:${webPort}`;
const env = {
  ...process.env,
  PUBLIC_URL: origin,
  APP_SECRET: randomBytes(32).toString('base64'),
  BOOKFACTORY_KEYRING: '',
  BOOKFACTORY_KEYRING_FILE: '',
  DATABASE_URL: `sqlite:///${join(dir, 'test.db').replaceAll('\\', '/')}`,
  BLOB_DIR: join(dir, 'blobs'),
  BOOKFACTORY_TEST_MAIL_SINK: sink,
  BOOKFACTORY_TEST_API_PORT: String(apiPort),
  BOOKFACTORY_TEST_PROXY: apiOrigin,
  BOOKFACTORY_TEST_PROVIDER: 'synthetic',
};
const server = spawn(python, ['e2e/test_server.py'], { env, stdio: 'inherit' });
const vite = spawn(process.execPath, ['node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', String(webPort), '--strictPort'], { env, stdio: 'inherit' });
let browser;
try {
  await expect.poll(async () => {
    try { return (await fetch(`${apiOrigin}/api/v1/auth/me`)).status; } catch { return 0; }
  }, { timeout: 25000 }).toBe(401);
  browser = await chromium.launch({ channel: 'chrome', headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(10000);
  await page.goto(origin);
  await page.getByLabel('Электронная почта').fill('maksim@kuchermg.ru');
  await page.getByRole('button', { name: 'Получить ссылку для входа' }).click();
  await page.getByText('Проверьте почту').waitFor();
  await page.goto(origin + '/login#token=' + await readFile(sink, 'utf8'));
  await expect(page.getByRole('heading', { name: 'Библиотека' })).toBeVisible();

  async function get(path) {
    const res = await page.request.get(origin + '/api/v1' + path);
    expect(res.status()).toBe(200);
    return res.json();
  }
  const { csrf_token } = await get('/auth/me');
  async function create(path, data) {
    const res = await page.request.post(origin + '/api/v1' + path, { data, headers: { Origin: origin, 'X-CSRF-Token': csrf_token } });
    expect(res.status()).toBe(201);
    return res.json();
  }
  async function synthetic(path) {
    const res = await page.request.post(apiOrigin + '/test/' + path);
    expect(res.status()).toBe(200);
    expect(await res.json()).toEqual({ transport: 'synthetic' });
  }
  const project = await create('/projects', { title: 'Почтовая история' });
  const book = await create(`/projects/${project.id}/books`, { title: 'Первая книга' });
  const scene = await create(`/projects/${project.id}/books/${book.id}/scenes`, { title: 'Конверт', text: 'Над дверью висел пустой конверт.' });

  await page.goto(origin + '/settings/ai');
  await expect(page.getByRole('heading', { name: 'Настройки ИИ' })).toBeVisible();
  const fixtureKey = 'synthetic-fixture-key-7860';
  async function connect(provider, name) {
    await page.getByRole('combobox', {name: /Провайдер/}).selectOption(provider);
    await page.getByLabel('Название', {exact: true}).fill(name);
    await page.getByLabel('API-ключ', {exact: true}).fill(fixtureKey);
    const response = page.waitForResponse(r => r.url().endsWith('/api/v1/providers') && r.request().method() === 'POST');
    await page.getByRole('button', {name: 'Подключить', exact: true}).click();
    const saved = await response;
    expect(saved.status()).toBe(201);
    const connection = await saved.json();
    await expect(page.getByLabel('API-ключ', {exact: true})).toHaveValue('');
    expect(JSON.stringify(await get('/providers'))).not.toContain(fixtureKey);
    const row = page.locator('.provider-row').filter({ hasText: name });
    const sync = page.waitForResponse(r => r.url().endsWith(`/api/v1/providers/${connection.id}/sync`));
    await row.getByRole('button', { name: 'Обновить', exact: true }).click();
    expect((await sync).status()).toBe(202);
    await synthetic(`sync-catalog/${connection.id}`);
    await row.getByRole('button', { name: 'Модели', exact: true }).click();
    return connection;
  }

  async function probe(model, type, id) {
    const card = page.locator('.model-list > div').filter({ has: page.getByText(model, { exact: true }) });
    await card.getByText('Проверить совместимость').click();
    await card.getByLabel('Тип проверки').selectOption(type);
    const probeResponse = page.waitForResponse(r => r.url().endsWith(`/api/v1/providers/${id}/probe`));
    await card.getByRole('button', { name: 'Проверить модель', exact: true }).click();
    const saved = await probeResponse;
    expect(saved.status()).toBe(200);
    expect((await saved.json()).result).toBe('supported');
  }
  const writer = await connect('openai', 'Локальный автор');
  for (const model of ['test-planner-primary', 'test-planner-reserve', 'test-planner-book']) await probe(model, 'text', writer.id);
  for (const model of ['test-extractor', 'test-book-auditor']) await probe(model, 'structured', writer.id);
  const critic = await connect('gemini', 'Локальный критик');
  await probe('test-critic', 'structured', critic.id);

  await page.getByRole('button', { name: 'Роли ИИ', exact: true }).click();
  await page.getByRole('button', { name: 'Настроить роль пошагово' }).click();
  const wizard = page.locator('[aria-label="Мастер назначения роли"]');
  await expect(wizard.getByRole('button', { name: 'Далее к выбору модели' })).toBeDisabled();
  await wizard.getByLabel('Профиль для мастера').selectOption('openai');
  await wizard.getByLabel('Какую роль настроить').selectOption('planner');
  await wizard.getByRole('button', { name: 'Далее к выбору модели' }).click();
  await expect(wizard.getByRole('option', { name: /Локальный критик/ })).toHaveAttribute('disabled', '');
  await wizard.getByRole('button', { name: 'Назад', exact: true }).click();
  await wizard.getByLabel('Профиль для мастера').selectOption('custom');
  await wizard.getByRole('button', { name: 'Далее к выбору модели' }).click();
  await wizard.getByLabel('Подключение').selectOption(writer.id);
  await wizard.getByLabel('Модель').selectOption('test-planner-primary');
  await wizard.getByRole('button', { name: 'Проверить выбор' }).click();
  await expect(wizard.getByText(/модель test-planner-primary/)).toBeVisible();
  await wizard.getByRole('button', { name: 'Применить к форме' }).click();
  expect((await get('/routing')).bindings.planner).toBeUndefined();

  async function openRole(title) {
    const details = page.locator('.role-detail').filter({ has: page.locator('summary').filter({hasText: title}) });
    const summary = details.locator('summary');
    if (!(await details.evaluate(el => el.open))) await summary.click();
    return details;
  }
  async function saveRoles() {
    const saved = page.waitForResponse(r => r.url().endsWith('/api/v1/routing') && r.request().method() === 'PUT');
    await page.getByRole('button', { name: 'Сохранить назначения', exact: true }).click();
    expect((await saved).status()).toBe(200);
  }
  let planner = await openRole('Планирование');
  await planner.getByRole('button', { name: 'Добавить резервную модель' }).click();
  await page.getByRole('button', { name: 'Сохранить назначения' }).click();
  await expect(page.getByRole('alert')).toContainText('Для каждой резервной модели выберите подключение, модель и причину.');
  expect((await get('/routing')).bindings.planner).toBeUndefined();
  const fallback = planner.locator('.fallback');
  await fallback.getByLabel('Подключение').selectOption(writer.id);
  await fallback.getByRole('combobox', { name: /^Модель/ }).selectOption('test-planner-reserve');
  for (const [role, connection, model] of [
    ['Проверка стиля', critic, 'test-critic'],
    ['Проверка канона', writer, 'test-book-auditor'],
    ['Извлечение фактов', writer, 'test-extractor'],
    ['Аудит серии', writer, 'test-book-auditor'],
  ]) {
    const form = await openRole(role);
    await form.getByLabel('Подключение').selectOption(connection.id);
    await form.getByRole('combobox', { name: /^Модель/ }).selectOption(model);
  }
  await saveRoles();
  const global = await get('/routing');
  expect(global.bindings.planner.fallbacks[0]).toMatchObject({ model: 'test-planner-reserve', reasons: ['model_unavailable'] });

  await page.reload();
  await page.getByRole('button', { name: 'Роли ИИ', exact: true }).click();
  await page.getByRole('combobox', { name: /^Серия/ }).selectOption(project.id);
  await page.getByRole('combobox', { name: /^Книга/ }).selectOption(book.id);
  const bookPath = `/routing?project_id=${project.id}&book_id=${book.id}`;
  expect((await get(bookPath)).sources.planner).toBe('workspace');
  planner = await openRole('Планирование');
  await expect(planner.getByText('Источник: Мастерская')).toBeVisible();
  await planner.getByRole('combobox', { name: /^Модель/ }).first().selectOption('test-planner-book');
  await saveRoles();
  expect((await get(bookPath)).sources.planner).toBe('book');
  expect((await get(bookPath)).bindings.planner.model).toBe('test-planner-book');
  await page.getByRole('button', { name: 'Проверить назначения', exact: true }).click();
  await expect(page.getByRole('listitem').filter({ hasText: 'planner · test-planner-book · responses' })).toBeVisible();
  planner = await openRole('Планирование');
  await planner.getByRole('button', { name: 'Наследовать после сохранения' }).click();
  await saveRoles();
  expect((await get(bookPath)).sources.planner).toBe('workspace');

  async function queuePlan(override) {
    await page.goto(`${origin}/runs?project=${project.id}&book=${book.id}&scene=${scene.id}#task-start`);
    const form = page.getByRole('heading', { name: 'Запустить задачу' }).locator('..').locator('form');
    await expect(form.getByLabel('Сцена')).toHaveValue(scene.id);
    await form.getByLabel('Действие').selectOption('plan');
    if (override) {
      await form.getByText('Модель для этого запуска').click();
      await form.getByLabel('Роль для запуска').selectOption('planner');
      await expect(form.getByRole('button', { name: 'Запустить', exact: true })).toBeDisabled();
      await form.getByLabel('Подключение').selectOption(writer.id);
      await form.getByRole('combobox', { name: /^Модель/ }).selectOption(override);
    }
    const queued = page.waitForResponse(r => r.url().endsWith('/api/v1/jobs') && r.request().method() === 'POST');
    await form.getByRole('button', { name: 'Запустить', exact: true }).click();
    const response = await queued;
    expect(response.status(), await response.text()).toBe(202);
    return response.json();
  }
  const regular = await queuePlan();
  await expect(page.getByRole('heading', { name: 'Результат задачи: Конверт' })).toBeVisible();
  await page.getByRole('button', { name: 'Пауза', exact: true }).click();
  await expect.poll(async () => (await get(`/jobs/${regular.id}`)).status).toBe('paused_user');
  await synthetic(`run-job/${regular.id}`);
  expect((await get(`/jobs/${regular.id}`)).steps).toHaveLength(0);
  await page.getByRole('button', { name: 'Продолжить', exact: true }).click();
  await expect.poll(async () => (await get(`/jobs/${regular.id}`)).status).toBe('queued');
  for (let i = 0; i < 3; i++) await synthetic(`run-job/${regular.id}`);
  const run = await get(`/jobs/${regular.id}`);
  expect(run.status, JSON.stringify(run.steps)).toBe('succeeded');
  expect(run.steps.find(step => step.role === 'planner' && step.status === 'succeeded')).toMatchObject({
    model: 'test-planner-reserve', actual_model: 'test-planner-reserve-fixture-version', fallback_index: 0,
  });
  expect(run.steps.find(step => step.role === 'proposal_reviewer' && step.status === 'succeeded')).toMatchObject({
    model: 'test-critic', actual_model: 'test-critic-fixture-version',
  });
  await expect(page.getByText('Независимая проверка предложения', {exact: true}).last()).toBeVisible();
  const trace = page.getByRole('region', { name: 'Модели в задаче' });
  await trace.locator('summary').click();
  await expect(trace.getByText('Резерв 1', {exact: true})).toBeVisible();
  await expect(trace.getByText('OpenAI · test-planner-reserve-fixture-version', {exact: true})).toBeVisible();
  await expect(trace.getByText('Тестовый транспорт', {exact: true}).first()).toBeVisible();

  const override = await queuePlan('test-planner-book');
  for (let i = 0; i < 2; i++) await synthetic(`run-job/${override.id}`);
  const overridden = await get(`/jobs/${override.id}`);
  expect(overridden.status, JSON.stringify(overridden.steps)).toBe('succeeded');
  expect(overridden.steps.find(step => step.role === 'planner' && step.status === 'succeeded')).toMatchObject({
    model: 'test-planner-book', actual_model: 'test-planner-book-fixture-version',
  });
  expect((await get(bookPath)).bindings.planner.model).toBe('test-planner-primary');
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Результат задачи: Конверт' })).toBeVisible();

  const base = `/projects/${project.id}`;
  const scenePath = `${base}/scenes/${scene.id}`;
  await page.goto(origin + base + '/world');
  await expect(page.getByText(/Сначала создайте карточку мира/)).toBeVisible();
  await page.getByLabel('Имя или название').fill('Лина');
  await page.getByRole('button', { name: 'Добавить карточку' }).click();
  const event = page.getByRole('heading', { name: 'Событие мира' }).locator('..').locator('form');
  await event.getByLabel('Значение').fill('Готова к переходу');
  await event.getByLabel('Момент в мире').fill('2');
  await event.getByLabel('Авторский источник').fill('Решение автора для теста');
  await event.getByRole('button', { name: 'Записать событие' }).click();
  const statePanel = page.getByRole('heading', { name: 'Состояние в момент действия' }).locator('..');
  await expect(statePanel.getByText('На этот момент нет зарегистрированного состояния.')).toBeVisible();
  await statePanel.getByLabel('Момент в мире').fill('3');
  await expect(statePanel.getByText('Готова к переходу')).toBeVisible();
  await statePanel.getByRole('combobox', { name: /^Слой/ }).selectOption('dream');
  await expect(statePanel.getByText('На этот момент нет зарегистрированного состояния.')).toBeVisible();

  await page.goto(origin + scenePath);
  const editor = page.getByLabel('Текст сцены');
  await expect(editor).toHaveText(scene.text);
  await editor.fill('На двери была записка.');
  await expect.poll(async () => (await get(scenePath)).text).toBe('На двери была записка.');
  await page.getByRole('button', { name: 'История версий' }).click();
  const restore = page.getByRole('button', { name: 'Восстановить', exact: true });
  await expect(restore).toHaveCount(2);
  const cancelled = page.waitForEvent('dialog').then(dialog => dialog.dismiss());
  await restore.last().click();
  await cancelled;
  await expect(editor).toHaveText('На двери была записка.');
  const confirmed = page.waitForEvent('dialog').then(dialog => dialog.accept());
  await restore.last().click();
  await confirmed;
  await expect(editor).toHaveText(scene.text);
  const restored = await get(scenePath);
  expect(restored.revision_id).not.toBe(scene.revision_id);
  expect(restored.accepted_revision_id).toBeNull();

  await page.goto(origin + base + '/documents');
  const newDocument = page.getByRole('heading', { name: 'Новый документ' }).locator('..').locator('form');
  for (const [kind, title] of [['plan', 'Утверждённый план'], ['style', 'Утверждённый стиль']]) {
    await newDocument.getByRole('combobox', { name: /^Тип/ }).selectOption(kind);
    await newDocument.getByLabel('Название').fill(title);
    await newDocument.getByLabel('Содержание').fill('Тестовая редакционная инструкция.');
    await newDocument.getByRole('button', { name: 'Сохранить черновик' }).click();
    const draft = page.locator('.document-row').filter({ has: page.getByText(title, {exact: true}) });
    await draft.getByRole('button', { name: 'Утвердить', exact: true }).click();
    await draft.getByRole('button', { name: 'Утвердить эту версию' }).click();
    await expect(draft.getByText(/Утверждён$/, { exact: false })).toBeVisible();
  }
  await page.goto(origin + scenePath);
  await page.getByText('План, время и точка зрения', {exact: true}).click();
  await page.getByRole('combobox', { name: /^Утверждённый план сцены/ }).selectOption({ label: 'Утверждённый план' });
  await page.getByLabel('Момент действия').fill('3');
  await page.getByLabel('Порядок чтения').fill('1');
  await page.getByRole('button', { name: 'Сохранить параметры сцены' }).click();
  await expect.poll(async () => (await get(`${scenePath}/scope`)).reading_order).toBe(1);

  async function reviewScene(expectedStatus) {
    await page.goto(`${origin}/runs?project=${project.id}&book=${book.id}&scene=${scene.id}&kind=review#task-start`);
    const form = page.getByRole('heading', { name: 'Запустить задачу' }).locator('..').locator('form');
    await expect(form.getByLabel('Сцена')).toHaveValue(scene.id);
    await expect(form.getByLabel('Действие')).toHaveValue('review');
    await expect(page.getByRole('region', { name: 'Работа над книгой' }).getByText(scene.title, {exact: true}).first()).toBeVisible();
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith('/api/v1/jobs') && r.request().method() === 'POST'),
      form.getByRole('button', { name: 'Запустить', exact: true }).press('Enter'),
    ]);
    expect(response.status(), await response.text()).toBe(202);
    const job = await response.json();
    for (let i = 0; i < 3; i++) await synthetic(`run-job/${job.id}`);
    const result = await get(`/jobs/${job.id}`);
    expect(result.steps.filter(step => ['extractor', 'continuity_reviewer', 'style_reviewer'].includes(step.role)))
      .toHaveLength(3);
    expect(result.steps.filter(step => ['extractor', 'continuity_reviewer', 'style_reviewer'].includes(step.role))
      .every(step => step.transport === 'test')).toBe(true);
    expect(result.steps.at(-1), JSON.stringify(result.steps)).toMatchObject({ role: 'final_validate', status: expectedStatus });
    const coverage = result.steps.at(-1).output.coverage.extraction_span_coverage;
    expect(coverage.method).toBe('independent-scene-spans-v1');
    expect(coverage.span_count).toBeGreaterThan(0);
    for (const role of ['continuity_reviewer', 'style_reviewer']) {
      expect(Object.keys(coverage.reviewers[role])).toHaveLength(coverage.span_count);
    }
    return result;
  }
  // Synthetic calls cannot prove production independence, even when both model
  // responses look satisfactory. Verify the ordinary HTTP boundary first.
  const syntheticReview = await reviewScene('INCONCLUSIVE');
  expect(syntheticReview.steps.at(-1).output.coverage.not_run).toContain('independent_review');
  const denied = await page.request.post(origin + '/api/v1' + scenePath + '/accept', {
    data: {check_id: syntheticReview.steps.at(-1).output.id, expected_revision_id: restored.revision_id, expected_canon_head_id: null},
    headers: {Origin: origin, 'X-CSRF-Token': csrf_token},
  });
  expect(denied.status()).toBe(409);
  expect((await get(scenePath)).accepted_revision_id).toBeNull();

  // Isolated loopback fixture allows testing the subsequent audit/release UI;
  // its evidence remains marked test and never claims a real provider call.
  await synthetic('enable-downstream-fixture');
  await reviewScene('PASS');
  await page.goto(origin + scenePath);
  await page.locator('.reports summary').filter({hasText: /Проверка пройдена/}).first().click();
  await page.getByRole('button', { name: 'Принять сцену по этому отчёту' }).click();
  await expect.poll(async () => (await get(scenePath)).accepted_revision_id).toBe(restored.revision_id);
  await reviewScene('PASS'); // Принятие меняет снимок канона, поэтому аудит требует новой проверки.

  await page.goto(`${origin}${base}?book=${book.id}#book-release`);
  const audit = page.waitForResponse(r => r.url().endsWith(`/books/${book.id}/audits`) && r.request().method() === 'POST');
  await page.getByRole('button', { name: 'Запустить аудит книги' }).click();
  const scheduled = await audit;
  expect(scheduled.status(), await scheduled.text()).toBe(202);
  const auditId = (await scheduled.json()).id;
  await synthetic(`run-book-audit/${auditId}`);
  const auditPath = `${base}/books/${book.id}/audits`;
  expect((await get(auditPath)).find(item => item.id === auditId)).toMatchObject({ status: 'queued', audit_phase: 'verification', primary_status: 'PASS' });
  await expect(page.getByText(/Повторная независимая проверка ещё не завершена/)).toBeVisible({timeout: 10000});
  await expect(page.getByRole('button', { name: 'Зафиксировать архивный выпуск' })).toHaveCount(0);
  const readiness = page.getByRole('region', { name: 'Литературная готовность книги' });
  await readiness.getByRole('button', { name: 'Показать сводку' }).click();
  await expect(readiness.getByText('Литературная готовность не подтверждена')).toBeVisible();
  await expect(readiness.getByRole('button', { name: 'Подготовить выпуск к публикации' })).toBeDisabled();
  await synthetic(`run-book-audit/${auditId}`);
  expect((await get(auditPath)).find(item => item.id === auditId)).toMatchObject({ status: 'PASS', audit_phase: 'complete', verification_status: 'PASS' });
  const releasePath = `${base}/books/${book.id}/releases`;
  const queuedRelease = page.waitForResponse(r => r.url().endsWith(releasePath) && r.request().method() === 'POST');
  await page.getByRole('button', { name: 'Зафиксировать архивный выпуск' }).click({ timeout: 10000 });
  const release = await queuedRelease;
  expect(release.status(), await release.text()).toBe(201);
  await expect(page.getByText('Архивный выпуск без заключения о готовности к публикации')).toBeVisible();
  expect((await get(releasePath))).toHaveLength(1);
  console.log('E2E: синтетическая проверка не допускает принятие; дальнейший сценарий аудита и архивного выпуска выполнен в изолированной тестовой конфигурации с синтетическим транспортом.');
} finally {
  if (browser) await browser.close();
  server.kill();
  vite.kill();
  await delay(500);
  await rm(dir, { recursive: true, force: true });
}
