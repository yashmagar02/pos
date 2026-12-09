/**
 * IndexedDB durable store for offline order queue (#461, M9.0).
 * Replaces localStorage persistence for queued orders.
 * See docs/architecture/india-pos/OFFLINE_ARCHITECTURE.md.
 */

import { OfflineCashQueueItem } from './offline-order-queue.service';

export const OFFLINE_QUEUE_IDB_NAME = 'pos_offline_v1';
export const OFFLINE_QUEUE_IDB_STORE = 'order_queue';
export const OFFLINE_QUEUE_IDB_KEY = 'cash_queue_v1';

/** Current queue schema version for migration tracking. */
export const OFFLINE_QUEUE_SCHEMA_VERSION = 1;

export interface OfflineQueueRecord {
  schema_version: number;
  items: OfflineCashQueueItem[];
  updated_at: string;
}

function openQueueDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === 'undefined') {
      reject(new Error('IndexedDB unavailable'));
      return;
    }
    const req = indexedDB.open(OFFLINE_QUEUE_IDB_NAME, 1);
    req.onerror = () => reject(req.error ?? new Error('IndexedDB open failed'));
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(OFFLINE_QUEUE_IDB_STORE)) {
        db.createObjectStore(OFFLINE_QUEUE_IDB_STORE);
      }
    };
    req.onsuccess = () => resolve(req.result);
  });
}

export async function readOfflineQueue(): Promise<OfflineCashQueueItem[] | null> {
  try {
    const db = await openQueueDb();
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(OFFLINE_QUEUE_IDB_STORE, 'readonly');
      const store = tx.objectStore(OFFLINE_QUEUE_IDB_STORE);
      const req = store.get(OFFLINE_QUEUE_IDB_KEY);
      req.onerror = () => reject(req.error ?? new Error('IndexedDB get failed'));
      req.onsuccess = () => {
        const val = req.result as OfflineQueueRecord | undefined;
        if (val && typeof val === 'object' && Array.isArray(val.items)) {
          resolve(val.items);
        } else {
          resolve(null);
        }
      };
      tx.oncomplete = () => db.close();
    });
  } catch {
    return null;
  }
}

export async function writeOfflineQueue(items: OfflineCashQueueItem[]): Promise<void> {
  try {
    const db = await openQueueDb();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(OFFLINE_QUEUE_IDB_STORE, 'readwrite');
      const store = tx.objectStore(OFFLINE_QUEUE_IDB_STORE);
      const record: OfflineQueueRecord = {
        schema_version: OFFLINE_QUEUE_SCHEMA_VERSION,
        items,
        updated_at: new Date().toISOString(),
      };
      const req = store.put(record, OFFLINE_QUEUE_IDB_KEY);
      req.onerror = () => reject(req.error ?? new Error('IndexedDB put failed'));
      req.onsuccess = () => resolve();
      tx.oncomplete = () => db.close();
      tx.onerror = () => reject(tx.error ?? new Error('IndexedDB write tx failed'));
    });
  } catch {
    /* ignore quota / private mode */
  }
}

/**
 * Migrate legacy localStorage queue to IndexedDB.
 * Runs once on service initialization. Safe to call repeatedly.
 */
export async function migrateLegacyQueue(): Promise<OfflineCashQueueItem[] | null> {
  try {
    const legacyRaw = localStorage.getItem('pos_offline_cash_queue_v1');
    if (!legacyRaw) {
      return null;
    }
    const legacy = JSON.parse(legacyRaw) as OfflineCashQueueItem[];
    if (!Array.isArray(legacy) || legacy.length === 0) {
      return null;
    }
    // Check if already migrated (IndexedDB has data)
    const existing = await readOfflineQueue();
    if (existing && existing.length > 0) {
      // Already migrated, clean up localStorage
      localStorage.removeItem('pos_offline_cash_queue_v1');
      return existing;
    }
    // Migrate: write to IndexedDB, then remove localStorage
    await writeOfflineQueue(legacy);
    localStorage.removeItem('pos_offline_cash_queue_v1');
    return legacy;
  } catch {
    /* ignore migration errors - localStorage will be used as fallback */
    return null;
  }
}