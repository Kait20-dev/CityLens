// Скриншоты демонстрационного стенда через Chrome DevTools Protocol.
//
// Без зависимостей: нужен Node.js ≥ 22 (встроенные fetch и WebSocket) и
// установленный Chrome/Chromium/Edge. Стенд должен быть запущен:
//   citylens-coverage serve --port 8765
// Запуск (из libs/citylens-coverage):
//   node demo/tools/screenshots.mjs [--base http://127.0.0.1:8765] [--out docs/screenshots] [--scale 1.5] [--only 01-district,03-camera]
// Путь к браузеру можно задать переменной CHROME_PATH.

import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

const arg = (name, def) => {
  const i = process.argv.indexOf(`--${name}`);
  return i > 0 ? process.argv[i + 1] : def;
};
const BASE = arg('base', 'http://127.0.0.1:8765');
const OUT = arg('out', 'docs/screenshots');
// 1,5: текст читается на слайдах, а 9 снимков занимают ≈ 5 МБ вместо ≈ 9 МБ при 2.
const SCALE = Number(arg('scale', '1.5'));
const WIDTH = Number(arg('width', '1600'));
const HEIGHT = Number(arg('height', '940'));
const ONLY = arg('only', '');

const SHOTS = [
  { name: '01-district', query: 'view=district', caption: 'Весь синтетический район, базовый сценарий' },
  { name: '02-intersection', query: 'view=intersection&zone=IX-01', caption: 'Перекрёсток Центральный проспект / Западный переулок' },
  { name: '03-camera', query: 'camera=CAM-16&view=camera', caption: 'Выбранная камера CAM-16: поле зрения, тени, уникальная область' },
  { name: '04-failure-before', query: 'scenario=s2-unique-offline&cmp=before&camera=CAM-01&view=camera', caption: 'Отказ CAM-01: до' },
  { name: '05-failure-after', query: 'scenario=s2-unique-offline&cmp=after&camera=CAM-01&view=camera', caption: 'Отказ CAM-01: после' },
  { name: '06-failure-changes', query: 'scenario=s2-unique-offline&cmp=changes&camera=CAM-01&view=camera', caption: 'Отказ CAM-01: области изменений' },
  { name: '07-glare', query: 'scenario=s4-glare&camera=CAM-19&view=camera', caption: 'Засветка CAM-19: динамическая слепая зона' },
  { name: '08-incomplete', query: 'scenario=s6-incomplete&view=district', caption: 'Неполные сведения: неизвестность не считается слепой зоной' },
  { name: '09-live-offline', query: 'act=CAM-16:camera_offline&cmp=changes&camera=CAM-16&view=camera', caption: 'Живой пересчёт: отключение CAM-16 на стенде (квартал B4)' },
];

function findChrome() {
  const env = process.env.CHROME_PATH;
  if (env && existsSync(env)) return env;
  const pf = process.env.ProgramFiles ?? 'C:\\Program Files';
  const pf86 = process.env['ProgramFiles(x86)'] ?? 'C:\\Program Files (x86)';
  const local = process.env.LOCALAPPDATA ?? '';
  const candidates = [
    path.join(pf, 'Google', 'Chrome', 'Application', 'chrome.exe'),
    path.join(local, 'Google', 'Chrome', 'Application', 'chrome.exe'),
    path.join(pf86, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
    '/usr/bin/chromium', '/usr/bin/chromium-browser', '/usr/bin/google-chrome',
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  ];
  const found = candidates.find((c) => c && existsSync(c));
  if (!found) throw new Error('браузер не найден: задайте CHROME_PATH');
  return found;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function devtoolsPort(profile, timeoutMs = 20000) {
  const file = path.join(profile, 'DevToolsActivePort');
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    if (existsSync(file)) {
      const [port] = readFileSync(file, 'utf8').split('\n');
      if (port) return Number(port);
    }
    await sleep(100);
  }
  throw new Error('браузер не открыл порт отладки');
}

class Cdp {
  constructor(url) {
    this.ws = new WebSocket(url);
    this.id = 0;
    this.waiting = new Map();
    this.ws.addEventListener('message', (e) => {
      const msg = JSON.parse(e.data);
      if (msg.method === 'Runtime.exceptionThrown') {
        console.error('page exception:', msg.params.exceptionDetails?.exception?.description ?? msg.params.exceptionDetails?.text);
      } else if (msg.method === 'Runtime.consoleAPICalled' && ['error', 'warning'].includes(msg.params.type)) {
        console.error(`page ${msg.params.type}:`, msg.params.args.map((a) => a.value ?? a.description).join(' '));
      }
      const w = this.waiting.get(msg.id);
      if (!w) return;
      this.waiting.delete(msg.id);
      if (msg.error) w.reject(new Error(msg.error.message));
      else w.resolve(msg.result);
    });
  }

  open() {
    return new Promise((resolve, reject) => {
      this.ws.addEventListener('open', resolve, { once: true });
      this.ws.addEventListener('error', reject, { once: true });
    });
  }

  send(method, params = {}) {
    const id = ++this.id;
    this.ws.send(JSON.stringify({ id, method, params }));
    return new Promise((resolve, reject) => this.waiting.set(id, { resolve, reject }));
  }

  async eval(expression) {
    const r = await this.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    return r.result?.value;
  }
}

async function capture(cdp, shot) {
  await cdp.send('Page.navigate', { url: `${BASE}/?${shot.query}` });
  const t0 = Date.now();
  let ready = false;
  while (!ready && Date.now() - t0 < 90000) {
    await sleep(300);
    ready = await cdp
      .eval("document.body?.dataset.ready === '1' && window.citylens?.map?.loaded() && !window.citylens.map.isMoving()")
      .catch(() => false);
  }
  if (!ready) {
    const state = await cdp
      .eval("JSON.stringify({mode: document.getElementById('mode')?.textContent, ready: document.body?.dataset.ready, style: window.citylens?.map?.isStyleLoaded(), loaded: window.citylens?.map?.loaded()})")
      .catch((e) => e.message);
    throw new Error(`${shot.name}: стенд не загрузился за 90 с (${state})`);
  }
  await sleep(800);
  const { data } = await cdp.send('Page.captureScreenshot', { format: 'png' });
  const file = path.join(OUT, `${shot.name}.png`);
  writeFileSync(file, Buffer.from(data, 'base64'));
  console.log(`${file}  ${shot.caption}`);
}

async function main() {
  const profile = mkdtempSync(path.join(tmpdir(), 'citylens-shots-'));
  const chrome = spawn(findChrome(), [
    '--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
    '--no-first-run', '--no-default-browser-check', '--hide-scrollbars',
    '--use-angle=swiftshader', '--enable-unsafe-swiftshader', `--window-size=${WIDTH},${HEIGHT}`, 'about:blank',
  ], { stdio: 'ignore' });
  try {
    const port = await devtoolsPort(profile);
    const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
    const page = targets.find((t) => t.type === 'page');
    const cdp = new Cdp(page.webSocketDebuggerUrl);
    await cdp.open();
    await cdp.send('Runtime.enable');
    await cdp.send('Emulation.setDeviceMetricsOverride', { width: WIDTH, height: HEIGHT, deviceScaleFactor: SCALE, mobile: false });
    mkdirSync(OUT, { recursive: true });
    for (const shot of SHOTS.filter((s) => !ONLY || ONLY.split(',').includes(s.name))) {
      await capture(cdp, shot);
    }
    await cdp.send('Browser.close').catch(() => {});
  } finally {
    chrome.kill();
    await sleep(500);
    rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  }
}

main().catch((e) => {
  console.error(e.message);
  process.exit(1);
});
