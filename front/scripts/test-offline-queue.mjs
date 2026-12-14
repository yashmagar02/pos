#!/usr/bin/env node
/**
 * Puppeteer test: offline queue persistence, cross-tab visibility and recovery (M9.2).
 *
 * Proves, in a real browser:
 *   1. a sale queued while the sync endpoint is blocked stays queued;
 *   2. it survives a page reload (IndexedDB, not memory);
 *   3. it is visible in a second tab of the same installation;
 *   4. release of the block + Retry keeps the same idempotency key and syncs once;
 *   5. the device id is generated once and reused.
 *
 * Usage (from front/):
 *   LOGIN_EMAIL=owner@example.test LOGIN_PASSWORD=secret node scripts/test-offline-queue.mjs
 *
 * Env:
 *   BASE_URL    App URL (default: first responding of 4203 / 4202 / 4200)
 *   LOGIN_EMAIL / LOGIN_PASSWORD   required (owner or manager with order permissions)
 *   HEADLESS    default headless; set 0 to watch
 *   PUPPETEER_EXECUTABLE_PATH      Chrome/Chromium path if not in a default location
 */

import { isHeadless } from './puppeteer-headless.mjs';
import { createRequire } from 'module';
const require = createRequire(import.meta.url);
const puppeteer = require('puppeteer-core');

const CHROME_CANDIDATES = [
  process.env.PUPPETEER_EXECUTABLE_PATH,
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
  '/usr/bin/google-chrome',
  '/usr/bin/chromium',
].filter(Boolean);

const SYNC_PATH = '/orders/offline-cash';

const results = [];
function check(name, ok, detail = '') {
  results.push({ name, ok });
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ` — ${detail}` : ''}`);
}

async function detectBaseUrl() {
  if (process.env.BASE_URL) return process.env.BASE_URL.replace(/\/$/, '');
  for (const port of [4203, 4202, 4200]) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/`, {
        method: 'HEAD',
        signal: AbortSignal.timeout(1500),
      });
      if (res.status < 500) return `http://127.0.0.1:${port}`;
    } catch (_) {
      /* try next */
    }
  }
  return null;
}

async function login(page, baseUrl, email, password) {
  await page.goto(new URL('/login', baseUrl).href, { waitUntil: 'networkidle2', timeout: 20000 });
  await page.type('input[type="email"]', email);
  await page.type('input[type="password"]', password);
  const submit = await page.$('button[type="submit"]');
  if (!submit) throw new Error('login form has no submit button');
  await submit.click();
  await page.waitForFunction(() => !location.pathname.startsWith('/login'), { timeout: 20000 });
}

/** Read the queue straight from IndexedDB (the authoritative store). */
async function readQueue(page) {
  return page.evaluate(
    () =>
      new Promise((resolve) => {
        const req = indexedDB.open('pos_offline_v1');
        req.onerror = () => resolve(null);
        req.onsuccess = () => {
          const db = req.result;
          if (!db.objectStoreNames.contains('order_queue')) {
            db.close();
            resolve([]);
            return;
          }
          const tx = db.transaction('order_queue', 'readonly');
          const get = tx.objectStore('order_queue').get('cash_queue_v1');
          get.onsuccess = () => {
            const rec = get.result;
            db.close();
            resolve(Array.isArray(rec?.items) ? rec.items : []);
          };
          get.onerror = () => {
            db.close();
            resolve(null);
          };
        };
      })
  );
}

async function queueOneSale(page) {
  await page.waitForSelector('.offline-cash-form select', { timeout: 20000 });
  // The first <select> is the product picker; its first option is the placeholder
  // ([ngValue]="null"), so pick option index 1 and let Angular read the mapped value.
  const selected = await page.evaluate(() => {
    const product = document.querySelector('.offline-cash-form select');
    if (!product || product.options.length < 2) return false;
    product.selectedIndex = 1;
    product.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  });
  if (!selected) throw new Error('no cached product available to queue a sale');
  await page.click('.offline-cash-form button.btn-primary');
  await page.waitForSelector('.offline-queue-table tbody tr', { timeout: 20000 });
}

async function main() {
  const baseUrl = await detectBaseUrl();
  if (!baseUrl) {
    console.error('No app reachable on 4203/4202/4200 — start the stack first.');
    process.exit(2);
  }
  const email = process.env.LOGIN_EMAIL;
  const password = process.env.LOGIN_PASSWORD;
  if (!email || !password) {
    console.error('LOGIN_EMAIL and LOGIN_PASSWORD are required (owner/manager user).');
    process.exit(2);
  }
  const headless = isHeadless();
  const executablePath = CHROME_CANDIDATES.find((p) => {
    try {
      return require('fs').existsSync(p);
    } catch {
      return false;
    }
  });
  if (!executablePath) {
    console.error('No Chrome found. Set PUPPETEER_EXECUTABLE_PATH.');
    process.exit(2);
  }

  console.log('BASE_URL:', baseUrl);
  console.log('Headless:', headless);

  const browser = await puppeteer.launch({
    executablePath,
    headless,
    defaultViewport: headless ? { width: 1400, height: 900 } : null,
    args: ['--no-sandbox', '--disable-setuid-sandbox'],
  });

  let blockingSync = true;
  const page = await browser.newPage();
  await page.setRequestInterception(true);
  page.on('request', (req) => {
    if (blockingSync && req.url().includes(SYNC_PATH) && req.method() === 'POST') {
      req.abort('failed');
      return;
    }
    req.continue();
  });

  try {
    await login(page, baseUrl, email, password);

    console.log('\n1. Queue a sale with the sync endpoint blocked');
    await page.goto(new URL('/staff/orders', baseUrl).href, { waitUntil: 'networkidle2', timeout: 25000 });
    await queueOneSale(page);
    let queue = await readQueue(page);
    check('sale landed in IndexedDB', Array.isArray(queue) && queue.length === 1, `${queue?.length ?? 'null'} item(s)`);
    const key = queue?.[0]?.idempotency_key;
    check('queue item has an idempotency key', typeof key === 'string' && key.length >= 8);
    check(
      'queue item is not marked synced while the server was unreachable',
      queue?.[0]?.status === 'pending' || queue?.[0]?.status === 'syncing',
      `status=${queue?.[0]?.status}`
    );

    console.log('\n2. Reload — the queue must survive');
    await page.reload({ waitUntil: 'networkidle2', timeout: 25000 });
    await page.waitForSelector('.offline-queue-table tbody tr', { timeout: 20000 });
    queue = await readQueue(page);
    check('queue survived reload', queue?.length === 1 && queue[0].idempotency_key === key);
    const rowClass = await page.evaluate(() => {
      const row = document.querySelector('.offline-queue-table tbody tr');
      return row ? row.className : null;
    });
    check('row shows as pending after reload', rowClass?.includes('st-pending'), String(rowClass));

    console.log('\n3. Second tab sees the same installation queue');
    const page2 = await browser.newPage();
    await page2.setRequestInterception(true);
    page2.on('request', (req) => {
      if (blockingSync && req.url().includes(SYNC_PATH) && req.method() === 'POST') {
        req.abort('failed');
        return;
      }
      req.continue();
    });
    await page2.goto(new URL('/staff/orders', baseUrl).href, { waitUntil: 'networkidle2', timeout: 25000 });
    const shared = await page2.evaluate(() => !!document.querySelector('.offline-queue-table tbody tr'));
    check('queued sale visible in a second tab', shared);

    console.log('\n4. Release the block — the automatic retry syncs the same key once');
    blockingSync = false;
    // Pending items are retried by the 15 s queue timer (no manual action needed
    // for a network failure); a `failed` validation error is what needs the button.
    await page.waitForFunction(
      () =>
        new Promise((resolve) => {
          const req = indexedDB.open('pos_offline_v1');
          req.onerror = () => resolve(false);
          req.onsuccess = () => {
            const db = req.result;
            const get = db.transaction('order_queue', 'readonly').objectStore('order_queue').get('cash_queue_v1');
            get.onsuccess = () => {
              db.close();
              resolve((get.result?.items ?? []).some((i) => i.status === 'synced'));
            };
          };
        }),
      { timeout: 60000, polling: 2000 }
    );
    // The other tab learns about the sync over BroadcastChannel.
    await page2.waitForFunction(
      () => !!document.querySelector('.offline-queue-table tbody tr.st-synced'),
      { timeout: 20000 }
    );
    check('second tab reflects the sync without a reload', true);
    queue = await readQueue(page);
    check('item is synced after release', queue?.[0]?.status === 'synced', `status=${queue?.[0]?.status}`);
    check('idempotency key unchanged by retry', queue?.[0]?.idempotency_key === key);
    check('server order id recorded', typeof queue?.[0]?.order_id === 'number');

    console.log('\n5. Device id is stable');
    const id1 = await page.evaluate(() => localStorage.getItem('pos_device_id_v1'));
    await page.reload({ waitUntil: 'networkidle2', timeout: 25000 });
    const id2 = await page.evaluate(() => localStorage.getItem('pos_device_id_v1'));
    check('device id generated', typeof id1 === 'string' && id1.startsWith('dev-'), String(id1));
    check('device id reused after reload', id1 === id2);

    await browser.close();
    const failed = results.filter((r) => !r.ok);
    console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
    process.exit(failed.length === 0 ? 0 : 1);
  } catch (err) {
    console.error('\nError:', err.message);
    await browser.close();
    process.exit(1);
  }
}

main();
