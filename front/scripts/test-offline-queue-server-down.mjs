#!/usr/bin/env node
/**
 * Puppeteer test: local server down (NOT a WAN outage), M9.2.1 Phase 4.
 *
 * Runs against the local Docker stack and stops the `back` container for real, so
 * the failure mode is a refused connection, not an aborted request.
 *
 *   1. log in, open /staff/orders;
 *   2. stop the backend;
 *   3. queue a take-away cash sale (accepted locally, stays pending);
 *   4. reload with the server still down: the queue is durable in IndexedDB, but
 *      the app cannot re-authenticate and sends staff to /login (documented);
 *   5. restart the backend and open the orders page again;
 *   6. the queued sale syncs automatically with the same idempotency key;
 *   7. a duplicate submission (same key + payload) returns the same order;
 *   8. an expired session parks the sale as `auth_required`; retry after re-login syncs it.
 *
 * Usage (from front/):
 *   LOGIN_EMAIL=owner@... LOGIN_PASSWORD=... node scripts/test-offline-queue-server-down.mjs
 *
 * Env:
 *   BASE_URL                  default 4202
 *   BACKEND_CONTAINER         default pos-back
 *   OFFLINE_TEST_SKIP_DOCKER  set 1 to skip steps 2/5 (queue + storage only)
 */

import { isHeadless } from './puppeteer-headless.mjs';
import { createRequire } from 'module';
import { execSync } from 'child_process';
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

const results = [];
function check(name, ok, detail = '') {
  results.push({ name, ok });
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ` — ${detail}` : ''}`);
}

const baseUrl = (process.env.BASE_URL || 'http://127.0.0.1:4202').replace(/\/$/, '');
const container = process.env.BACKEND_CONTAINER || 'pos-back';
const skipDocker = process.env.OFFLINE_TEST_SKIP_DOCKER === '1';

function docker(cmd, timeout = 60000) {
  return execSync(`docker ${cmd}`, { encoding: 'utf8', stdio: 'pipe', timeout }).trim();
}

async function waitForHealth(timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(`${baseUrl}/api/health`, { signal: AbortSignal.timeout(3000) });
      if (res.ok) return true;
    } catch {
      /* not up yet */
    }
    await new Promise((r) => setTimeout(r, 2000));
  }
  return false;
}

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
            resolve(null);
          };
        };
      })
  );
}

/** Poll IndexedDB until this key reaches one of the wanted statuses. */
async function waitForStatus(page, key, wanted, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  let last = null;
  while (Date.now() < deadline) {
    const queue = await readQueue(page);
    const item = queue?.find((i) => i.idempotency_key === key);
    if (item) {
      last = item.status;
      if (wanted.includes(item.status)) return item;
    }
    await new Promise((r) => setTimeout(r, 1500));
  }
  console.log(`   (last status for ${key}: ${last})`);
  return null;
}

async function login(page, email, password) {
  await page.goto(`${baseUrl}/login`, { waitUntil: 'networkidle2', timeout: 30000 });
  await page.type('input[type="email"]', email);
  await page.type('input[type="password"]', password);
  await (await page.$('button[type="submit"]')).click();
  await page.waitForFunction(() => !location.pathname.startsWith('/login'), { timeout: 30000 });
}

async function openOrders(page) {
  await page.goto(`${baseUrl}/staff/orders`, { waitUntil: 'networkidle2', timeout: 30000 });
  await page.waitForSelector('.offline-cash-form select', { timeout: 30000 });
}

async function queueOneSale(page) {
  const selected = await page.evaluate(() => {
    const product = document.querySelector('.offline-cash-form select');
    if (!product || product.options.length < 2) return false;
    product.selectedIndex = 1;
    product.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  });
  if (!selected) throw new Error('no cached product available to queue a sale');
  await page.click('.offline-cash-form button.btn-primary');
  await page.waitForSelector('.offline-queue-table tbody tr', { timeout: 30000 });
}

/** Every queue key currently stored (used to spot the newly queued sale). */
async function queueKeys(page) {
  return (await readQueue(page))?.map((i) => i.idempotency_key) ?? [];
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
  if (!skipDocker) {
    const status = docker(`inspect -f "{{.State.Running}}" ${container}`);
    if (status !== 'true') throw new Error(`${container} is not running; start the stack first`);
  }

  const browser = await puppeteer.launch({
    executablePath,
    headless: isHeadless(),
    defaultViewport: { width: 1400, height: 900 },
    args: ['--no-sandbox', '--disable-setuid-sandbox'],
  });
  const page = await browser.newPage();
  let backendStopped = false;
  let exitCode = 1;

  try {
    await login(page, email, password);

    console.log('\n1. Open the orders page while the backend is up');
    await openOrders(page);
    check('orders page ready with a cached product list', true);

    console.log(`\n2. Stop the backend container (${container})`);
    if (!skipDocker) {
      docker(`stop -t 5 ${container}`);
      backendStopped = true;
      check('backend is unreachable', !(await waitForHealth(15000)));
    } else {
      check('docker steps skipped (OFFLINE_TEST_SKIP_DOCKER=1)', true);
    }

    console.log('\n3. Queue a sale while the server is down');
    await queueOneSale(page);
    const firstKey = (await readQueue(page))?.at(-1)?.idempotency_key;
    check('sale has an idempotency key', typeof firstKey === 'string' && firstKey.length >= 8);
    const pending = await waitForStatus(page, firstKey, ['pending'], 30000);
    check('sale is durable in IndexedDB and pending', !!pending, `status=${pending?.status}`);
    check('sale has no server order id yet', pending?.order_id == null, String(pending?.order_id));

    console.log('\n4. Reload the page with the server still down');
    await page.reload({ waitUntil: 'domcontentloaded', timeout: 30000 });
    let redirected = true;
    try {
      await page.waitForFunction(() => location.pathname.startsWith('/login'), { timeout: 10000 });
    } catch {
      redirected = false;
    }
    check(
      'reload lands on /login (no cached session to re-authenticate)',
      redirected,
      new URL(page.url()).pathname
    );
    const afterReload = (await readQueue(page))?.find((i) => i.idempotency_key === firstKey);
    check(
      'queued sale survived the reload',
      afterReload?.idempotency_key === firstKey,
      `status=${afterReload?.status}`
    );
    check('sale is still not marked synced', afterReload?.status !== 'synced', `status=${afterReload?.status}`);

    console.log('\n5. Restart the backend');
    if (backendStopped) {
      docker(`start ${container}`);
      backendStopped = false;
      check('backend is reachable again', await waitForHealth(120000));
    } else {
      check('backend was never stopped (skip mode)', true);
    }

    console.log('\n6. The queued sale syncs automatically');
    await openOrders(page);
    const synced = await waitForStatus(page, firstKey, ['synced'], 200000);
    check('sale synced after the server returned', synced?.status === 'synced', `status=${synced?.status}`);
    check('idempotency key unchanged across restart', synced?.idempotency_key === firstKey);
    check('server order id recorded', typeof synced?.order_id === 'number', String(synced?.order_id));

    console.log('\n7. Duplicate submission with the same key and payload');
    const duplicate = await page.evaluate(async (item) => {
      const body = {
        idempotency_key: item.idempotency_key,
        table_id: item.table_id,
        items: item.items,
        customer_name: item.customer_name ?? null,
        notes: item.notes ?? null,
        client_created_at: item.client_created_at,
        payment_intent: item.payment_intent || 'cash',
        device_id: item.device_id,
      };
      const post = async () => {
        const res = await fetch('/api/orders/offline-cash', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'include',
          body: JSON.stringify(body),
        });
        return { status: res.status, body: await res.json().catch(() => null) };
      };
      return { first: await post(), second: await post() };
    }, synced);
    check(
      'both duplicate submissions succeeded',
      duplicate.first.status === 200 && duplicate.second.status === 200,
      `${duplicate.first.status}/${duplicate.second.status}`
    );
    check(
      'duplicate submission returned the original order',
      duplicate.first.body?.order_id === duplicate.second.body?.order_id &&
        duplicate.first.body?.order_id === synced?.order_id,
      `${duplicate.first.body?.order_id}/${duplicate.second.body?.order_id}`
    );

    console.log('\n8. Expired session while a sale is queued');
    const cdp = await page.createCDPSession();
    await cdp.send('Network.clearBrowserCookies');
    const before = await queueKeys(page);
    await queueOneSale(page);
    const secondKey = (await queueKeys(page)).find((k) => !before.includes(k));
    check('second sale queued', typeof secondKey === 'string', String(secondKey));
    const parked = await waitForStatus(page, secondKey, ['auth_required'], 60000);
    check('expired session parks the sale as auth_required', parked?.status === 'auth_required', `status=${parked?.status}`);
    check('parked sale is not marked synced', parked?.status !== 'synced', `status=${parked?.status}`);

    await login(page, email, password);
    await openOrders(page);
    await page.waitForSelector('.offline-queue-table tbody tr.st-auth_required .btn-secondary', {
      timeout: 30000,
    });
    await page.click('.offline-queue-table tbody tr.st-auth_required .btn-secondary');
    const recovered = await waitForStatus(page, secondKey, ['synced'], 60000);
    check('retry after re-login syncs the parked sale', recovered?.status === 'synced', `status=${recovered?.status}`);
    check('parked sale kept its idempotency key', recovered?.idempotency_key === secondKey);

    await browser.close();
    const failed = results.filter((r) => !r.ok);
    console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
    exitCode = failed.length === 0 ? 0 : 1;
  } catch (err) {
    console.error('\nError:', err.message);
    await browser.close();
    exitCode = 1;
  } finally {
    // Never leave the local stack with the backend stopped (process.exit would skip this).
    if (backendStopped) {
      try {
        docker(`start ${container}`);
        console.log(`(recovery) started ${container}`);
      } catch (e) {
        console.error(`(recovery) could not start ${container}: ${e.message}`);
      }
    }
  }
  process.exit(exitCode);
}

main();
