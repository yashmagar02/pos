/**
 * Single opener for the offline IndexedDB database (M9.2).
 *
 * The menu cache and the order queue live in the same database. Each module used
 * to open version 1 and create only its own store, so whichever ran first won and
 * the other store never existed. One opener, one version, both stores.
 */

export const OFFLINE_IDB_NAME = 'pos_offline_v1';

/** v1 created one store per module; v2 guarantees both exist. */
export const OFFLINE_IDB_VERSION = 2;

export const OFFLINE_MENU_STORE = 'menu_cache';
export const OFFLINE_QUEUE_STORE = 'order_queue';

const ALL_STORES = [OFFLINE_MENU_STORE, OFFLINE_QUEUE_STORE];

export function openOfflineDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === 'undefined') {
      reject(new Error('IndexedDB unavailable'));
      return;
    }
    const req = indexedDB.open(OFFLINE_IDB_NAME, OFFLINE_IDB_VERSION);
    req.onerror = () => reject(req.error ?? new Error('IndexedDB open failed'));
    req.onblocked = () => reject(new Error('IndexedDB upgrade blocked by another tab'));
    req.onupgradeneeded = () => {
      const db = req.result;
      for (const store of ALL_STORES) {
        if (!db.objectStoreNames.contains(store)) db.createObjectStore(store);
      }
    };
    req.onsuccess = () => resolve(req.result);
  });
}
