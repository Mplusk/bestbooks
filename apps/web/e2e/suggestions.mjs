// Full UI with synthetic model responses. No external AI provider is called.
import { chromium, expect } from '@playwright/test';
import { spawn } from 'node:child_process';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createServer } from 'node:net';
import { setTimeout as delay } from 'node:timers/promises';

const dir = await mkdtemp(join(tmpdir(), 'bookfactory-suggestions-'));
const python = process.platform === 'win32' ? resolve('../api/.venv/Scripts/python.exe') : resolve('../api/.venv/bin/python');
async function port() {
  return new Promise((ok, fail) => {
    const server = createServer();
    server.once('error', fail);
    server.listen(0, '127.0.0.1', () => { const p = server.address().port; server.close(() => ok(p)); });
  });
}
const apiPort = await port(), webPort = await port(), origin = `http://localhost:${webPort}`;
const sink = join(dir, 'mail.txt');
const env = { ...process.env, PUBLIC_URL: origin, APP_SECRET: 'test-secret-not-for-production',
  DATABASE_URL: `sqlite:///${join(dir, 'test.db').replaceAll('\\', '/')}`,
  BOOKFACTORY_TEST_MAIL_SINK: sink, BOOKFACTORY_TEST_API_PORT: String(apiPort),
  BOOKFACTORY_TEST_PROXY: `http://127.0.0.1:${apiPort}`, BLOB_DIR: join(dir, 'blobs') };
const server = spawn(python, ['e2e/test_server.py'], { env, stdio: 'inherit' });
const vite = spawn(process.execPath, ['node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', String(webPort), '--strictPort'], { env, stdio: 'inherit' });
let browser;
try {
  for (let i = 0; i < 80; i++) {
    try { if ((await fetch(`${origin}/api/v1/auth/me`)).status === 401) break; } catch {}
    await delay(250);
    if (i === 79) throw new Error('test server did not start');
  }
  browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext();
  const page = await context.newPage();
  const tasks = new Map();
  let submissions = 0;
  await page.route(/\/api\/v1\/routing(?:\?.*)?$/, route => route.fulfill({ json: { bindings: {
    planner: { model: 'writer-test', connection_id: 'a' }, style_reviewer: { model: 'critic-test', connection_id: 'b' },
  } } }));
  await page.route(/\/api\/v1\/providers$/, route => route.fulfill({ json: { items: [
    { id: 'a', name: 'Автор', provider: 'openai', enabled: true },
    { id: 'b', name: 'Критик', provider: 'gemini', enabled: true },
  ] } }));
  await page.route(/\/api\/v1\/text-suggestions(?:\/by-key\/[^/]+)?$/, async route => {
    const request = route.request();
    if (request.method() === 'POST') {
      submissions++;
      const key = request.headers()['idempotency-key'];
      const input = request.postDataJSON();
      const task = { id: 'synthetic', status: 'succeeded', phase: 'review', input, context_current: true,
        variants: ['Кот и ночная почта'], model: 'writer-test', provider: 'openai',
        review_model: 'critic-test', review_provider: 'gemini', transport: 'test',
        verdicts: [{ index: 1, status: 'PASS', reason: 'Подходит' }] };
      tasks.set(key, task);
      await route.fulfill({ status: 202, json: task });
    } else {
      const key = decodeURIComponent(new URL(request.url()).pathname.split('/').pop());
      const task = tasks.get(key);
      await route.fulfill(task ? { json: task } : { status: 404, json: { detail: 'Задача не найдена' } });
    }
  });
  await page.goto(origin);
  await page.getByLabel('Электронная почта').fill('maksim@kuchermg.ru');
  await page.getByRole('button', { name: 'Получить ссылку для входа' }).click();
  await page.getByText('Проверьте почту').waitFor();
  let token;
  for (let i = 0; i < 50; i++) {
    try { token = await readFile(sink, 'utf8'); break; } catch { await delay(100); }
  }
  if (!token) throw new Error('test mail not delivered');
  await page.goto(origin + '/login#token=' + token);
  await page.getByRole('heading', { name: 'Библиотека' }).waitFor();

  for (const width of [1440, 768, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await page.evaluate(() => localStorage.clear());
    await page.reload();
    await page.getByRole('button', { name: 'Создать проект' }).click();
    const dialog = page.getByRole('dialog');
    const title = dialog.getByLabel('Название', { exact: true });
    await title.fill('Письмо для друга');
    await dialog.getByRole('button', { name: 'Предложить варианты' }).first().click();
    await expect(dialog.getByText(/writer-test/)).toBeVisible();
    await expect(dialog.getByText(/critic-test/)).toBeVisible();
    await expect(dialog.getByText(/Оба запроса могут быть платными/)).toBeVisible();
    await dialog.getByRole('button', { name: 'Сгенерировать' }).click();
    await expect(dialog.getByText('Кот и ночная почта')).toBeVisible();
    if (process.env.BOOKFACTORY_E2E_SCREENSHOTS) await page.screenshot({ path: join(process.env.BOOKFACTORY_E2E_SCREENSHOTS, `suggestions-${width}.png`) });
    const before = submissions;
    await page.reload();
    await page.getByRole('button', { name: 'Создать проект' }).click();
    await dialog.getByLabel('Название', { exact: true }).fill('Другая история');
    await dialog.getByRole('button', { name: 'Предложить варианты' }).first().click();
    await expect(dialog.getByText('Кот и ночная почта')).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'Выбрать вариант 1' })).toBeDisabled();
    await dialog.getByLabel('Название', { exact: true }).fill('Письмо для друга');
    await expect(dialog.getByRole('button', { name: 'Выбрать вариант 1' })).toBeEnabled();
    await dialog.getByRole('button', { name: 'Выбрать вариант 1' }).click();
    await expect(dialog.getByLabel('Название', { exact: true })).toHaveValue('Кот и ночная почта');
    expect(submissions).toBe(before);
    const keys = await page.evaluate(() => Object.keys(localStorage).map(k => localStorage.getItem(k)));
    expect(keys.join()).not.toContain('Письмо для друга');
    const bounds = await dialog.boundingBox();
    if (!bounds || bounds.x < -1 || bounds.x + bounds.width > width + 1) throw new Error(`Диалог выходит за экран ${width}`);
  }
  console.log('E2E: варианты и независимая проверка на 1440/768/390, восстановление и блокировка устаревшего ввода; тестовый транспорт.');
} finally {
  if (browser) await browser.close();
  server.kill(); vite.kill();
  await delay(500);
  await rm(dir, { recursive: true, force: true });
}
