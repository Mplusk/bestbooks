import { chromium } from '@playwright/test';
import { spawn } from 'node:child_process';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { createServer } from 'node:net';

const dir = await mkdtemp(join(tmpdir(), 'bookfactory-e2e-'));
const sink = join(dir, 'mail.txt');
const python = process.platform === 'win32' ? resolve('../api/.venv/Scripts/python.exe') : resolve('../api/.venv/bin/python');
async function freePort(){return await new Promise((ok,fail)=>{const s=createServer();s.once('error',fail);s.listen(0,'127.0.0.1',()=>{const p=s.address().port;s.close(()=>ok(p))})})}
const apiPort=await freePort(), webPort=await freePort(), origin=`http://localhost:${webPort}`;
const env = { ...process.env, PUBLIC_URL: origin, APP_SECRET: 'test-secret-not-for-production', DATABASE_URL: `sqlite:///${join(dir, 'test.db').replaceAll('\\', '/')}`, BOOKFACTORY_TEST_MAIL_SINK: sink, BOOKFACTORY_TEST_API_PORT:String(apiPort), BOOKFACTORY_TEST_PROXY:`http://127.0.0.1:${apiPort}` };
const server = spawn(python, ['e2e/test_server.py'], { env, stdio: 'inherit' });
const vite = spawn(process.execPath, ['node_modules/vite/bin/vite.js','--host','127.0.0.1','--port',String(webPort),'--strictPort'], { env, stdio: 'inherit' });
let browser;
try {
  for (let i=0; i<80; i++) { try { const r=await fetch(`${origin}/api/v1/auth/me`); if(r.status===401) break; } catch {} await delay(250); if(i===79) throw new Error('test server did not start'); }
  browser=await chromium.launch({channel:'chrome',headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:900}});
  await page.goto(origin);
  await page.getByLabel('Электронная почта').fill('maksim@kuchermg.ru');
  await page.getByRole('button',{name:'Получить ссылку для входа'}).click();
  await page.getByText('Проверьте почту').waitFor();
  let token; for(let i=0;i<50;i++){try{token=await readFile(sink,'utf8');break}catch{await delay(100)}}
  if(!token) throw new Error('test mail not delivered');
  await page.goto(origin+'/login#token='+token);
  await page.getByRole('heading',{name:'Библиотека'}).waitFor();
  await page.getByRole('button',{name:'Создать проект'}).click();
  await page.getByLabel('Название',{exact:true}).fill('Песок и море');
  await page.getByRole('button',{name:'Создать проект',exact:true}).last().click();
  await page.getByRole('heading',{name:'Песок и море'}).waitFor();
  await page.getByPlaceholder('Название книги').fill('Первая книга');
  await page.getByRole('button',{name:'Добавить книгу'}).click();
  await page.getByText('Первая книга').first().waitFor();
  await page.getByPlaceholder('Название сцены').fill('Начало');
  await page.getByRole('button',{name:'Добавить сцену'}).click();
  await page.getByRole('link',{name:/Начало/}).click();
  await page.getByLabel('Текст сцены').fill('Над заливом поднялся ветер.');
  await page.getByText('Сохранено',{exact:false}).waitFor();
  await page.reload();
  await page.getByText('Над заливом поднялся ветер.').waitFor();
  await page.getByRole('link',{name:'К проекту'}).click();
  const download=page.waitForEvent('download');
  await page.getByRole('link',{name:'Скачать TXT'}).click();
  const exported=await download;
  const exportText=await readFile(await exported.path(),'utf8');
  if(!exportText.includes('Над заливом поднялся ветер.')) throw new Error('Экспорт не содержит сохранённую сцену');
  await page.getByLabel('Загрузить текст для предварительного просмотра').setInputFiles({name:'scene.txt',mimeType:'text/plain',buffer:Buffer.from('Новая сцена у маяка.')});
  await page.getByRole('button',{name:'Предпросмотр'}).click();
  await page.getByRole('button',{name:'Создать черновую сцену'}).click();
  await page.getByText('Текст импортирован как черновая сцена.').waitFor();
  await page.getByRole('link',{name:'План и стиль'}).click();
  await page.getByLabel('Название').fill('План первой книги');
  await page.getByLabel('Содержание').fill('Лина прибывает в порт и начинает расследование.');
  await page.getByRole('button',{name:'Сохранить черновик'}).click();
  await page.getByText('План первой книги').waitFor();
  await page.setViewportSize({width:390,height:844});
  await page.getByLabel('Открыть меню').click();
  await page.getByRole('link',{name:'Библиотека'}).first().click();
  await page.getByRole('heading',{name:'Библиотека'}).waitFor();
  console.log('E2E: вход, проект, книга, сцена, автосохранение, экспорт, импорт, план и мобильная навигация прошли.');
} finally {
  if(browser) await browser.close();
  server.kill(); vite.kill();
  await delay(500);
  await rm(dir,{recursive:true,force:true});
}
