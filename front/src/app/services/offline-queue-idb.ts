/**
 * IndexedDB durable store for offline order queue (#461, M9.0, M9.2).
 * IndexedDB is authoritative; localStorage is a compatibility mirror only.
 * See docs/architecture/india-pos/OFFLINE_ARCHITECTURE.md.
 */

import { OfflineCashQueueItem } from './offline-order-queue.service';
import { OFFLINE_IDB_NAME, OFFLINE_QUEUE_STORE, openOfflineDb } from './offline-idb';

export { OFFLINE_IDB_NAME };
export const OFFLINE_QUEUE_IDB_STORE = 'order_queue';
export const OFFLINE_QUEUE_IDB_KEY = 'cash_queue_v1';

/** Legacy localStorage queue; read once, then merged and removed. */
export const OFFLINE_QUEUE_LEGACY_KEY = 'pos_offline_cash_queue_v1';

/** Current queue schema version for migration tracking. */
export const OFFLINE_QUEUE_SCHEMA_VERSION = 2;

export interface OfflineQueueRecord {
  schema_version: number;
  items: OfflineCashQueueItem[];
  updated_at: string;
}

function openQueueDb(): Promise<IDBDatabase> {
  return openOfflineDb();
}

function requestToPromise<T>(req: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error ?? new Error('IndexedDB request failed'));
  });
}

/**
 * Run `fn` inside one transaction. Read-write transactions are only released
 * once committed, so the caller sees a durable result (or a thrown error).
 */
async function withStore<T>(
  mode: IDBTransactionMode,
  fn: (store: IDBObjectStore) => Promise<T>
): Promise<T> {
  const db = await openQueueDb();
  try {
    const tx = db.transaction(OFFLINE_QUEUE_IDB_STORE, mode);
    const completed = new Promise<void>((resolve, reject) => {
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error ?? new Error('IndexedDB transaction failed'));
      tx.onabort = () => reject(tx.error ?? new Error('IndexedDB transaction aborted'));
    });
    const result = await fn(tx.objectStore(OFFLINE_QUEUE_IDB_STORE));
    if (mode === 'readwrite') await completed;
    return result;
  } finally {
    db.close();
  }
}

function asItems(value: unknown): OfflineCashQueueItem[] {
  const record = value as OfflineQueueRecord | undefined;
  return Array.isArray(record?.items) ? record!.items : [];
}

function toRecord(items: OfflineCashQueueItem[]): OfflineQueueRecord {
  return {
    schema_version: OFFLINE_QUEUE_SCHEMA_VERSION,
    items,
    updated_at: new Date().toISOString(),
  };
}

/** Read the queue. Returns null when nothing is stored *or* storage is unusable. */
export async function readOfflineQueue(): Promise<OfflineCashQueueItem[] | null> {
  try {
    return await withStore('readonly', async (store) => {
      const val = await requestToPromise(store.get(OFFLINE_QUEUE_IDB_KEY));
      const items = asItems(val);
      return items.length > 0 ? items : null;
    });
  } catch {
    return null;
  }
}

/** Replace the whole queue. Throws when the write cannot be committed. */
export async function writeOfflineQueue(items: OfflineCashQueueItem[]): Promise<void> {
  await withStore('readwrite', async (store) => {
    await requestToPromise(store.put(toRecord(items), OFFLINE_QUEUE_IDB_KEY));
  });
}

/** Append one item without rewriting another tab's records. Throws on failure. */
export async function appendQueueItem(item: OfflineCashQueueItem): Promise<void> {
  await withStore('readwrite', async (store) => {
    const items = asItems(await requestToPromise(store.get(OFFLINE_QUEUE_IDB_KEY)));
    if (items.some((it) => it.idempotency_key === item.idempotency_key)) return;
    await requestToPromise(store.put(toRecord([...items, item]), OFFLINE_QUEUE_IDB_KEY));
  });
}

/**
 * Merge `patch` into the single item with `key`, atomically.
 * Returns the fresh queue, or null when the item is gone (another tab synced
 * and compacted it). Throws when the transaction cannot commit.
 */
export async function updateQueueItem(
  key: string,
  patch: Partial<OfflineCashQueueItem>
): Promise<OfflineCashQueueItem[] | null> {
  return withStore('readwrite', async (store) => {
    const items = asItems(await requestToPromise(store.get(OFFLINE_QUEUE_IDB_KEY)));
    const index = items.findIndex((it) => it.idempotency_key === key);
    if (index < 0) return null;
    items[index] = { ...items[index], ...patch };
    await requestToPromise(store.put(toRecord(items), OFFLINE_QUEUE_IDB_KEY));
    return items;
  });
}

/** Remove items by key. Throws when the transaction cannot commit. */
export async function removeQueueItems(keys: string[]): Promise<void> {
  if (keys.length === 0) return;
  const drop = new Set(keys);
  await withStore('readwrite', async (store) => {
    const items = asItems(await requestToPromise(store.get(OFFLINE_QUEUE_IDB_KEY)));
    const kept = items.filter((it) => !drop.has(it.idempotency_key));
    await requestToPromise(store.put(toRecord(kept), OFFLINE_QUEUE_IDB_KEY));
  });
}

/**
 * Coerce a persisted (possibly pre-M9.2 or corrupted) record into a valid item.
 * A record that cannot be identified is returned as `failed` so it stays
 * visible; only records with no idempotency key at all are dropped, because
 * they can never be synced or retried.
 */
export function normalizeQueueItem(raw: unknown): OfflineCashQueueItem | null {
  if (!raw || typeof raw !== 'object') return null;
  const r = raw as Partial<OfflineCashQueueItem>;
  const key = typeof r.idempotency_key === 'string' ? r.idempotency_key.trim() : '';
  if (!key) return null;

  const status = r.status;
  const known =
    status === 'pending' ||
    status === 'syncing' ||
    status === 'synced' ||
    status === 'failed' ||
    status === 'auth_required';
  const items = Array.isArray(r.items)
    ? r.items.filter((it) => it && typeof it.product_id === 'number')
    : [];
  const usable = items.length > 0 && typeof r.table_id === 'number';

  return {
    ...r,
    idempotency_key: key,
    table_id: typeof r.table_id === 'number' ? r.table_id : 0,
    items,
    payment_intent: r.payment_intent === 'card' ? 'card' : 'cash',
    client_created_at:
      typeof r.client_created_at === 'string' ? r.client_created_at : new Date().toISOString(),
    status: usable ? (known ? (status as OfflineCashQueueItem['status']) : 'pending') : 'failed',
    error: usable ? (typeof r.error === 'string' ? r.error : undefined) : 'invalid_payload',
  };
}

/**
 * Merge the legacy localStorage queue into IndexedDB (M9.2 / Q-08).
 * Records are de-duplicated by idempotency key, and the legacy key is only
 * removed once every identifiable record is present in IndexedDB.
 *
 * Returns the merged queue, or null when there is no legacy data to merge.
 */
export async function migrateLegacyQueue(): Promise<OfflineCashQueueItem[] | null> {
  let legacy: unknown[] = [];
  try {
    const raw = localStorage.getItem(OFFLINE_QUEUE_LEGACY_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as unknown;
    if (Array.isArray(parsed)) legacy = parsed;
  } catch {
    return null;
  }
  if (legacy.length === 0) {
    try {
      localStorage.removeItem(OFFLINE_QUEUE_LEGACY_KEY);
    } catch {
      /* ignore */
    }
    return null;
  }

  const existing = (await readOfflineQueue()) ?? [];
  const merged = new Map(existing.map((it) => [it.idempotency_key, it]));
  let added = 0;
  for (const rawItem of legacy) {
    const item = normalizeQueueItem(rawItem);
    if (!item || merged.has(item.idempotency_key)) continue;
    merged.set(item.idempotency_key, item);
    added += 1;
  }

  if (added > 0) {
    try {
      await writeOfflineQueue([...merged.values()]);
    } catch {
      // Storage unusable: keep localStorage so nothing is lost.
      return null;
    }
  }

  const persisted = await readOfflineQueue();
  const persistedKeys = new Set((persisted ?? []).map((it) => it.idempotency_key));
  const allPresent = legacy.every((rawItem) => {
    const item = normalizeQueueItem(rawItem);
    return item ? persistedKeys.has(item.idempotency_key) : true;
  });
  if (allPresent) {
    try {
      localStorage.removeItem(OFFLINE_QUEUE_LEGACY_KEY);
    } catch {
      /* ignore */
    }
  }
  return persisted ?? [...merged.values()];
}
