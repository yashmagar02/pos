#!/usr/bin/env node
/**
 * Puppeteer test: browser site data cleared while a sale waits to sync (M9.2.1 Phase 4).
 *
 * This is the destructive case, tested separately from a server-down or WAN outage:
 *
 *   1. a cash sale is queued while the sync endpoint is blocked (status pending);
 *   2. the browser's IndexedDB + localStorage for the app are cleared, as Chrome's
 *      "Clear site data" does (a real clear also drops the session cookie);
 *   3. after a reload the queue is empty and the sale is gone — it was never sent;
 *   4. nothing resurrects it, and the UI never claims it was saved.
 *
 * The product therefore warns staff not to clear browser data while sales are
 * pending; it does not promise recovery afterwards.
 *
 * Usage (from front/):
 *   LOGIN_EMAIL=owner@... LOGIN_PASSWORD=... node scripts/test-offline-queue-storage-loss.mjs
 *
 * Env:
 *   BASE_URL   app URL (default 4202)
 *   HEADLESS   default headless; set 0 to watch
 */

import { isHeadless } from './puppeteer-headless.mjs';
import { createRequire } from 'module';
const require = createRequire(import.meta.url);
const puppeteer = require('puppeteer-core');

const SYNC_PATH = '/api/orders/offline-cash';

const CHROME_CANDIDATES = [
  process.env.PUPPETEER_EXECUTABLE_PATH,
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
  '/usr/bin/google-chrome',
  '/usr/bin/chromium',
].filter(Boolean);

const results = [];
function check(name, ok, detail = '') {
  results.push({ name, ok });
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ` — ${detail}` : ''}`);
}

const baseUrl = (process.env.BASE_URL || 'http://127.0.0.1:4202').replace(/\/$/, '');

async function readQueue(page) {
  return page.evaluate(
    () =>
      new Promise((resolve) => {
        const req = indexedDB.open('pos_offline_v1');
        req.onerror = () => resolve([]);
        req.onsuccess = () => {
          const db = req.result;
          if (!db.objectStoreNames.contains('order_queue')) {
            db.close();
            resolve([]);
            return;
          }
          const get = db
            .transaction('order_queue', 'readonly')
            .objectStore('order_queue')
            .get('cash_queue_v1');
          get.onsuccess = () => {
            const rec = get.result;
            db.close();
            resolve(Array.isArray(rec?.items) ? rec.items : []);
          };
          get.onerror = () => {
            db.close();
            resolve([]);
          };
        };
      })
  );
}

async function waitForStatus(page, key, wanted, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const item = (await readQueue(page)).find((i) => i.idempotency_key === key);
    if (item && wanted.includes(item.status)) return item;
    await new Promise((r) => setTimeout(r, 1000));
  }
  return null;
}

async function main() {
  const email = process.env.LOGIN_EMAIL;
  const password = process.env.LOGIN_PASSWORD;
  if (!email || !password) {
    console.error('LOGIN_EMAIL and LOGIN_PASSWORD are required (owner/manager user).');
    process.exit(2);
  }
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

  const browser = await puppeteer.launch({
    executablePath,
    headless: isHeadless(),
    defaultViewport: { width: 1400, height: 900 },
    args: ['--no-sandbox', '--disable-setuid-sandbox'],
  });
  const page = await browser.newPage();
  page.on('request', (req) => {
    if (req.url().includes(SYNC_PATH) && req.method() === 'POST') {
      req.abort('failed');
      return;
    }
    req.continue();
  });
  await page.setRequestInterception(true);

  try {
    await page.goto(`${baseUrl}/login`, { waitUntil: 'networkidle2', timeout: 30000 });
    await page.type('input[type="email"]', email);
    await page.type('input[type="password"]', password);
    await (await page.$('button[type="submit"]')).click();
    await page.waitForFunction(() => !location.pathname.startsWith('/login'), { timeout: 30000 });

    console.log('\n1. Queue a sale while the sync endpoint is blocked');
    await page.goto(`${baseUrl}/staff/orders`, { waitUntil: 'networkidle2', timeout: 30000 });
    await page.waitForSelector('.offline-cash-form select', { timeout: 30000 });
    await page.evaluate(() => {
      const product = document.querySelector('.offline-cash-form select');
      product.selectedIndex = 1;
      product.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await page.click('.offline-cash-form button.btn-primary');
    await page.waitForSelector('.offline-queue-table tbody tr', { timeout: 30000 });
    const key = (await readQueue(page)).at(-1)?.idempotency_key;
    check('sale has an idempotency key', typeof key === 'string' && key.length >= 8);
    const pending = await waitForStatus(page, key, ['pending'], 30000);
    check('sale is queued and pending, not sent', pending?.status === 'pending', `status=${pending?.status}`);
    check('storage warning is shown to staff', await page.evaluate(() => !!document.querySelector('.offline-queue-warning')));

    console.log('\n2. Clear the site data (IndexedDB + localStorage)');
    const cdp = await page.createCDPSession();
    await cdp.send('Storage.clearDataForOrigin', {
      origin: new URL(baseUrl).origin,
      storageTypes: 'indexeddb,localstorage',
    });
    const cleared = await readQueue(page);
    check('IndexedDB queue is empty right after the clear', cleared.length === 0, `${cleared.length} item(s)`);

    console.log('\n3. Reload: the queued sale is gone');
    await page.reload({ waitUntil: 'networkidle2', timeout: 30000 });
    await page.waitForSelector('.offline-cash-form select', { timeout: 30000 });
    const after = await readQueue(page);
    check('queue is still empty after the reload', after.length === 0, `${after.length} item(s)`);
    check(
      'no queue row is rendered',
      !(await page.evaluate(() => !!document.querySelector('.offline-queue-table tbody tr')))
    );
    check(
      'the UI never claims the lost sale was saved',
      !(await page.evaluate((prefix) => document.body.innerText.includes(prefix), key.slice(0, 8)))
    );

    console.log('\n4. Nothing resurrects the sale');
    await page.reload({ waitUntil: 'networkidle2', timeout: 30000 });
    await page.waitForSelector('.offline-cash-form select', { timeout: 30000 });
    check('a second reload does not recover it', (await readQueue(page)).length === 0);

    await browser.close();
    const failed = results.filter((r) => !r.ok);
    console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
    console.log(
      'NOTE: this proves the loss. It does not prove recovery; only an operator-held copy\n' +
        '      (server order id, receipt, day-close log) can resolve it after site data is cleared.'
    );
    process.exit(failed.length === 0 ? 0 : 1);
  } catch (err) {
    console.error('\nError:', err.message);
    await browser.close();
    process.exit(1);
  }
}

main();
