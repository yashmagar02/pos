import { Injectable, computed, inject, signal, PLATFORM_ID } from '@angular/core';
import { isPlatformBrowser } from '@angular/common';
import { firstValueFrom } from 'rxjs';
import { ApiService, Product, Table } from './api.service';
import { ConnectivityService } from './connectivity.service';
import { getDeviceId } from './device-id.service';
import {
  OfflineMenuCacheRecord,
  readOfflineMenuCache,
  writeOfflineMenuCache,
} from './offline-menu-idb';
import {
  appendQueueItem,
  migrateLegacyQueue,
  normalizeQueueItem,
  readOfflineQueue,
  removeQueueItems,
  updateQueueItem,
  writeOfflineQueue,
} from './offline-queue-idb';

/** Legacy localStorage mirror; IndexedDB is the durable source of truth (#461). */
const CACHE_KEY = 'pos_offline_cache_v1';
/** Compatibility mirror (read-only fallback); never used for migration. */
const OFFLINE_QUEUE_MIRROR_KEY = 'pos_offline_cash_queue_mirror_v1';
/** Cross-tab notification + sync lock names (M9.2). */
const CHANNEL_NAME = 'pos_offline_queue';
const SYNC_LOCK_NAME = 'pos_offline_queue_sync';
/** A `syncing` claim older than this is treated as abandoned (tab crash). */
export const STALE_SYNC_MS = 120_000;
/** Keep synced history this long so staff can see the outcome. */
const SYNCED_KEEP_MS = 60 * 60 * 1000;
const SYNCED_KEEP_MAX = 5;

/** Soft UI hint when cache is older than target offline window (~2h). */
export const OFFLINE_CACHE_STALE_MS = 2 * 60 * 60 * 1000;

export type OfflinePaymentIntent = 'cash' | 'card';

/** `auth_required` pauses the queue until staff log in again (M9.2 / Q-10). */
export type OfflineQueueStatus =
  | 'pending'
  | 'syncing'
  | 'synced'
  | 'failed'
  | 'auth_required';

export interface OfflineCashQueueItem {
  idempotency_key: string;
  /** Owning tenant, stamped at enqueue. Never flushed across tenants (M9.2 / Q-04). */
  tenant_id?: number;
  table_id: number;
  items: { product_id: number; quantity: number; notes?: string }[];
  customer_name?: string;
  notes?: string;
  /** cash = paid on sync; card = unpaid ticket, collect card online (#333). */
  payment_intent: OfflinePaymentIntent;
  client_created_at: string;
  product_names?: string[];
  /** Display-only estimate from the cached price; the server re-prices on sync. */
  amount_cents?: number;
  status: OfflineQueueStatus;
  error?: string;
  order_id?: number;
  needs_payment?: boolean;
  attempts?: number;
  /** Set when the item is claimed for syncing; drives stale-claim recovery. */
  claimed_at?: string;
  synced_at?: string;
}

export type OfflineCache = OfflineMenuCacheRecord;

export interface OfflineQueueSummary {
  total: number;
  pending: number;
  syncing: number;
  failed: number;
  authRequired: number;
  synced: number;
  oldestPendingAgeMs: number | null;
}

/**
 * Local queue + IndexedDB product/table cache for offline sales
 * (#319 cash, #333 deferred card, #461 durable menu cache, M9.2 reliability).
 */
@Injectable({ providedIn: 'root' })
export class OfflineOrderQueueService {
  private readonly api = inject(ApiService);
  private readonly connectivity = inject(ConnectivityService);
  private readonly platformId = inject(PLATFORM_ID);

  private readonly queueSignal = signal<OfflineCashQueueItem[]>([]);
  private readonly cacheSignal = signal<OfflineCache | null>(null);
  private readonly storageErrorSignal = signal<string | null>(null);
  private readonly lastSyncAtSignal = signal<number | null>(null);
  private flushing = false;
  private channel: BroadcastChannel | null = null;

  readonly queue = this.queueSignal.asReadonly();
  readonly storageError = this.storageErrorSignal.asReadonly();
  readonly cache = this.cacheSignal.asReadonly();

  /** Everything that still needs to reach the server. */
  readonly pendingCount = computed(
    () => this.summary().pending + this.summary().failed + this.summary().authRequired
  );
  readonly summary = computed<OfflineQueueSummary>(() => {
    const now = Date.now();
    const out: OfflineQueueSummary = {
      total: 0,
      pending: 0,
      syncing: 0,
      failed: 0,
      authRequired: 0,
      synced: 0,
      oldestPendingAgeMs: null,
    };
    for (const q of this.queueSignal()) {
      out.total += 1;
      if (q.status === 'pending') out.pending += 1;
      else if (q.status === 'syncing') {
        if (this.isStaleClaim(q, now)) out.pending += 1;
        else out.syncing += 1;
      } else if (q.status === 'failed') out.failed += 1;
      else if (q.status === 'auth_required') out.authRequired += 1;
      else out.synced += 1;

      if (q.status !== 'synced') {
        const age = now - this.createdMs(q);
        if (Number.isFinite(age) && (out.oldestPendingAgeMs === null || age > out.oldestPendingAgeMs)) {
          out.oldestPendingAgeMs = age;
        }
      }
    }
    return out;
  });

  readonly lastSyncAt = this.lastSyncAtSignal.asReadonly();

  readonly cacheIsStale = computed(() => {
    const c = this.cacheSignal();
    if (!c?.updated_at) return false;
    const t = Date.parse(c.updated_at);
    if (!Number.isFinite(t)) return false;
    return Date.now() - t > OFFLINE_CACHE_STALE_MS;
  });

  constructor() {
    if (!isPlatformBrowser(this.platformId)) return;
    void this.init();
    void this.hydrateCacheFromIdb();
    window.addEventListener('online', () => void this.flush());
    setInterval(() => {
      // Do not use pendingCount(): it is memoized on the queue signal, so a claim
      // that *becomes* stale 2 minutes later would never be noticed. isDue()
      // re-evaluates against the current clock.
      if (this.connectivity.isServerReachable() && this.hasDueItems()) {
        void this.flush();
      }
    }, 15_000);
  }

  /** Load the queue and start listening to other tabs. */
  private async init(): Promise<void> {
    await this.loadQueueFromIdb();
    this.startCrossTabChannel();
  }

  private startCrossTabChannel(): void {
    if (typeof BroadcastChannel === 'undefined') return;
    try {
      this.channel = new BroadcastChannel(CHANNEL_NAME);
      this.channel.onmessage = () => void this.reloadFromIdb();
    } catch {
      this.channel = null;
    }
  }

  private notifyOtherTabs(): void {
    try {
      this.channel?.postMessage({ type: 'queue-changed', at: Date.now() });
    } catch {
      /* channel closed */
    }
  }

  private async loadQueueFromIdb(): Promise<void> {
    try {
      const merged = await migrateLegacyQueue();
      if (merged) {
        this.queueSignal.set(merged);
        return;
      }
      const fromIdb = await readOfflineQueue();
      this.queueSignal.set((fromIdb ?? []).map((q) => normalizeQueueItem(q) ?? q));
    } catch {
      this.storageErrorSignal.set('queue_read_failed');
    }
  }

  /** Re-read the authoritative store after another tab changed it. */
  private async reloadFromIdb(): Promise<void> {
    const items = await readOfflineQueue();
    if (items) this.queueSignal.set(items);
  }

  refreshCacheFromServer(): void {
    if (!isPlatformBrowser(this.platformId)) return;
    const user = this.api.getCurrentUser();
    if (!user?.tenant_id) return;
    this.api.getProducts().subscribe({
      next: (products: Product[]) => {
        this.api.getTables().subscribe({
          next: (tables: Table[]) => {
            const takeAway = tables.find((t) => this.isTakeAwayName(t.name));
            const cache: OfflineCache = {
              tenant_id: user.tenant_id ?? null,
              products: (products || [])
                .filter((p) => p.id != null)
                .map((p) => ({
                  id: p.id as number,
                  name: p.name,
                  price_cents: p.price_cents,
                })),
              take_away_table: takeAway?.id
                ? { id: takeAway.id, name: takeAway.name }
                : null,
              updated_at: new Date().toISOString(),
            };
            this.persistCache(cache);
          },
        });
      },
    });
  }

  async enqueueCashSale(opts: {
    productId: number;
    quantity: number;
    customerName?: string;
    paymentIntent?: OfflinePaymentIntent;
  }): Promise<OfflineCashQueueItem | null> {
    const cache = this.cacheSignal();
    const table = cache?.take_away_table;
    if (!table) return null;
    const product = cache?.products.find((p) => p.id === opts.productId);
    if (!product || opts.quantity < 1) return null;

    const user = this.api.getCurrentUser();
    const intent: OfflinePaymentIntent = opts.paymentIntent === 'card' ? 'card' : 'cash';
    const item: OfflineCashQueueItem = {
      idempotency_key: this.newKey(),
      tenant_id: user?.tenant_id ?? cache?.tenant_id ?? undefined,
      table_id: table.id,
      items: [{ product_id: opts.productId, quantity: opts.quantity }],
      customer_name: opts.customerName?.trim() || undefined,
      payment_intent: intent,
      client_created_at: new Date().toISOString(),
      product_names: [product.name],
      amount_cents: product.price_cents * opts.quantity,
      status: 'pending',
    };

    try {
      await appendQueueItem(item);
      this.storageErrorSignal.set(null);
    } catch {
      // Nothing durable was written: say so instead of pretending the sale is safe.
      this.storageErrorSignal.set('queue_write_failed');
    }
    this.queueSignal.set([...this.queueSignal(), item]);
    await this.mirrorToLocalStorage(this.queueSignal());
    this.notifyOtherTabs();
    if (this.connectivity.isServerReachable()) {
      void this.flush();
    }
    return item;
  }

  /**
   * Push queued sales to the server.
   *
   * Only `pending` (and stale `syncing`) items are sent automatically. `failed`
   * and `auth_required` items wait for an explicit operator action so a
   * permanent validation error is not retried every 15 seconds (M9.2 / Q-05).
   */
  async flush(): Promise<void> {
    if (this.flushing || !isPlatformBrowser(this.platformId)) return;
    if (!this.connectivity.isServerReachable()) return;
    const user = this.api.getCurrentUser();
    if (!user?.tenant_id) return;

    this.flushing = true;
    try {
      await this.withSyncLock(async () => {
        const items = (await readOfflineQueue()) ?? this.queueSignal();
        this.queueSignal.set(items);
        for (const q of items) {
          if (!this.isDue(q)) continue;
          if (this.ownerTenant(q) !== user.tenant_id) {
            await this.markFailed(q.idempotency_key, 'tenant_mismatch');
            continue;
          }
          const keepGoing = await this.syncOne(q);
          if (!keepGoing) break;
        }
        await this.compact();
        await this.mirrorToLocalStorage(this.queueSignal());
        this.notifyOtherTabs();
      });
    } finally {
      this.flushing = false;
    }
  }

  /** Operator retry: keeps the original idempotency key (M9.2 / Q-05). */
  async retryItem(key: string): Promise<void> {
    const item = this.queueSignal().find((q) => q.idempotency_key === key);
    if (!item || item.status === 'syncing' || item.status === 'synced') return;
    await this.patch(key, { status: 'pending', error: undefined, claimed_at: undefined });
    this.notifyOtherTabs();
    await this.flush();
  }

  /** Drop a failed item. Only offered for records the server will never accept. */
  async discardItem(key: string): Promise<void> {
    try {
      await removeQueueItems([key]);
      this.storageErrorSignal.set(null);
    } catch {
      this.storageErrorSignal.set('queue_write_failed');
    }
    this.queueSignal.set(this.queueSignal().filter((q) => q.idempotency_key !== key));
    await this.mirrorToLocalStorage(this.queueSignal());
    this.notifyOtherTabs();
  }

  private async syncOne(q: OfflineCashQueueItem): Promise<boolean> {
    const claimed = await this.patch(q.idempotency_key, {
      status: 'syncing',
      error: undefined,
      claimed_at: new Date().toISOString(),
      attempts: (q.attempts ?? 0) + 1,
    });
    if (!claimed) return true; // another tab took it or it was compacted

    try {
      const res = await firstValueFrom(
        this.api.syncOfflineCashOrder({
          idempotency_key: q.idempotency_key,
          table_id: q.table_id,
          items: q.items,
          customer_name: q.customer_name,
          notes: q.notes,
          client_created_at: q.client_created_at,
          payment_intent: q.payment_intent || 'cash',
          device_id: getDeviceId(),
        })
      );
      await this.patch(q.idempotency_key, {
        status: 'synced',
        order_id: res.order_id,
        needs_payment: !!res.needs_payment,
        error: undefined,
        claimed_at: undefined,
        synced_at: new Date().toISOString(),
      });
      this.lastSyncAtSignal.set(Date.now());
      return true;
    } catch (err: unknown) {
      const detail = this.errorDetail(err);
      const status = (err as { status?: number })?.status;
      if (status === 401 || status === 403) {
        // Session expired: pause instead of burning retries.
        await this.patch(q.idempotency_key, {
          status: 'auth_required',
          error: 'auth_required',
          claimed_at: undefined,
        });
        return false;
      }
      if (status == null || status === 0 || status >= 500) {
        // Network blip or server restart: keep it pending and resume later.
        await this.patch(q.idempotency_key, {
          status: 'pending',
          error: detail,
          claimed_at: undefined,
        });
        return false;
      }
      await this.patch(q.idempotency_key, {
        status: 'failed',
        error: detail,
        claimed_at: undefined,
      });
      return true; // one bad record must not block the rest of the queue
    }
  }

  /** Update one item durably and refresh the in-memory view. */
  private async patch(
    key: string,
    changes: Partial<OfflineCashQueueItem>
  ): Promise<boolean> {
    try {
      const items = await updateQueueItem(key, changes);
      if (!items) {
        // Gone from the store (another tab compacted it): drop it locally too.
        this.queueSignal.set(this.queueSignal().filter((q) => q.idempotency_key !== key));
        return false;
      }
      this.storageErrorSignal.set(null);
      this.queueSignal.set(items);
      return true;
    } catch {
      this.storageErrorSignal.set('queue_write_failed');
      this.queueSignal.set(
        this.queueSignal().map((q) =>
          q.idempotency_key === key ? { ...q, ...changes } : q
        )
      );
      return true;
    }
  }

  private async markFailed(key: string, error: string): Promise<void> {
    await this.patch(key, { status: 'failed', error, claimed_at: undefined });
  }

  /** Run the flush under a cross-tab lock so one item is never claimed twice. */
  private async withSyncLock(fn: () => Promise<void>): Promise<void> {
    const locks = (
      navigator as unknown as {
        locks?: {
          request: (
            name: string,
            opts: { ifAvailable: boolean },
            cb: (lock: unknown) => Promise<void>
          ) => Promise<void>;
        };
      }
    ).locks;
    if (locks?.request) {
      await locks.request(SYNC_LOCK_NAME, { ifAvailable: true }, async (lock) => {
        if (!lock) return; // another tab is already flushing
        await fn();
      });
      return;
    }
    // shortcut: without Web Locks two tabs may claim the same item; the server
    // idempotency ledger still prevents a duplicate order. Upgrade if Safari
    // becomes a supported terminal.
    await fn();
  }

  private isDue(q: OfflineCashQueueItem, now = Date.now()): boolean {
    if (q.status === 'pending') return true;
    if (q.status === 'syncing') return this.isStaleClaim(q, now);
    return false;
  }

  /** Freshly evaluated "is there anything to send?", including stale claims. */
  private hasDueItems(): boolean {
    const now = Date.now();
    return this.queueSignal().some((q) => this.isDue(q, now));
  }

  private isStaleClaim(q: OfflineCashQueueItem, now: number): boolean {
    const claimed = q.claimed_at ? Date.parse(q.claimed_at) : NaN;
    if (!Number.isFinite(claimed)) return true;
    return now - claimed > STALE_SYNC_MS;
  }

  private ownerTenant(q: OfflineCashQueueItem): number | null {
    if (typeof q.tenant_id === 'number') return q.tenant_id;
    // Pre-M9.2 record: fall back to the cached menu owner, never to "whatever
    // tenant happens to be logged in now".
    const cached = this.cacheSignal()?.tenant_id;
    return typeof cached === 'number' ? cached : null;
  }

  private createdMs(q: OfflineCashQueueItem): number {
    const t = Date.parse(q.client_created_at);
    return Number.isFinite(t) ? t : NaN;
  }

  /** Keep a short synced history so staff can see what just happened. */
  private async compact(): Promise<void> {
    const now = Date.now();
    const kept: OfflineCashQueueItem[] = [];
    let syncedKept = 0;
    for (const q of [...this.queueSignal()].reverse()) {
      if (q.status !== 'synced') {
        kept.push(q);
        continue;
      }
      const syncedAt = q.synced_at ? Date.parse(q.synced_at) : NaN;
      const fresh = !Number.isFinite(syncedAt) || now - syncedAt < SYNCED_KEEP_MS;
      if (fresh && syncedKept < SYNCED_KEEP_MAX) {
        kept.push(q);
        syncedKept += 1;
      }
    }
    kept.reverse();
    if (kept.length !== this.queueSignal().length) {
      this.queueSignal.set(kept);
      try {
        await writeOfflineQueue(kept);
        this.storageErrorSignal.set(null);
      } catch {
        this.storageErrorSignal.set('queue_write_failed');
      }
    }
  }

  private async hydrateCacheFromIdb(): Promise<void> {
    const fromIdb = await readOfflineMenuCache();
    const fromLs = this.cacheSignal();
    if (fromIdb) {
      if (!fromLs || this.isNewerOrEqual(fromIdb.updated_at, fromLs.updated_at)) {
        this.cacheSignal.set(fromIdb);
        this.mirrorCacheToLocalStorage(fromIdb);
      }
      return;
    }
    if (fromLs) {
      await writeOfflineMenuCache(fromLs);
    }
  }

  private isNewerOrEqual(a: string, b: string): boolean {
    const ta = Date.parse(a);
    const tb = Date.parse(b);
    if (!Number.isFinite(ta)) return false;
    if (!Number.isFinite(tb)) return true;
    return ta >= tb;
  }

  private persistCache(cache: OfflineCache): void {
    this.cacheSignal.set(cache);
    this.mirrorCacheToLocalStorage(cache);
    void writeOfflineMenuCache(cache);
  }

  private mirrorCacheToLocalStorage(cache: OfflineCache): void {
    try {
      localStorage.setItem(CACHE_KEY, JSON.stringify(cache));
    } catch {
      /* ignore quota */
    }
  }

  private async mirrorToLocalStorage(items: OfflineCashQueueItem[]): Promise<void> {
    try {
      localStorage.setItem(OFFLINE_QUEUE_MIRROR_KEY, JSON.stringify(items));
    } catch {
      /* mirror only */
    }
  }

  private newKey(): string {
    if (typeof crypto !== 'undefined' && crypto.randomUUID) {
      return crypto.randomUUID().replace(/-/g, '').slice(0, 32);
    }
    return `offline${Date.now()}${Math.random().toString(36).slice(2, 10)}`;
  }

  private isTakeAwayName(name: string | undefined): boolean {
    const n = (name || '').trim().toLowerCase();
    return n === 'take away' || n === 'home ordering' || n === 'takeaway' || n === 'take-away';
  }

  private errorDetail(err: unknown): string {
    const e = err as { error?: { detail?: unknown }; message?: string; status?: number };
    const d = e?.error?.detail;
    if (typeof d === 'string') return d;
    if (e?.message) return e.message;
    return 'sync_failed';
  }
}
