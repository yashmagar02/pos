import { Component, OnInit, inject, signal, computed, ChangeDetectionStrategy } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { TranslateModule } from '@ngx-translate/core';
import { ConnectivityService } from '../services/connectivity.service';
import {
  OfflineCashQueueItem,
  OfflineOrderQueueService,
  OfflinePaymentIntent,
  OfflineQueueStatus,
} from '../services/offline-order-queue.service';
import { PermissionService } from '../services/permission.service';
import { ApiService } from '../services/api.service';

@Component({
  selector: 'app-offline-cash-sale',
  standalone: true,
  imports: [FormsModule, TranslateModule],
  template: `
    <section class="offline-cash" [class.offline-cash--warn]="!connectivity.isOnline()">
      <div class="offline-cash-head">
        <h2>{{ 'OFFLINE.CASH_SALE_TITLE' | translate }}</h2>
        <span
          class="offline-status"
          [class.offline-status--ok]="connectivity.isOnline()"
          [class.offline-status--warn]="connectivity.isWanDegraded()"
          [class.offline-status--bad]="connectivity.isServerUnreachable()"
          role="status"
        >
          @if (connectivity.isOnline()) {
            {{ 'OFFLINE.STATUS_ONLINE' | translate }}
          } @else if (connectivity.isWanDegraded()) {
            {{ 'OFFLINE.STATUS_DEGRADED' | translate }}
          } @else {
            {{ 'OFFLINE.STATUS_OFFLINE' | translate }}
          }
        </span>
      </div>
      <p class="offline-cash-hint">{{ 'OFFLINE.CASH_SALE_HINT' | translate }}</p>
      <p class="offline-cash-hint offline-cash-hint--secondary">{{ 'OFFLINE.CARD_DEFERRED_HINT' | translate }}</p>

      @if (queue.storageError()) {
        <p class="offline-cash-error" role="alert">
          {{ 'OFFLINE.STORAGE_ERROR' | translate }} — {{ 'OFFLINE.STORAGE_ERROR_HINT' | translate }}
        </p>
      }
      @if (summary().authRequired > 0) {
        <p class="offline-cash-error" role="alert">{{ 'OFFLINE.AUTH_REQUIRED_HINT' | translate }}</p>
      }

      @if (cacheUpdatedLabel()) {
        <p class="offline-cache-meta">{{ 'OFFLINE.CACHE_UPDATED_AT' | translate: { time: cacheUpdatedLabel() } }}</p>
      }
      @if (queue.cacheIsStale() && cacheProducts().length > 0) {
        <p class="offline-cache-stale">{{ 'OFFLINE.CACHE_STALE_HINT' | translate }}</p>
      }
      @if (!hasTakeAway()) {
        <p class="offline-cash-error">{{ 'OFFLINE.NO_TAKE_AWAY' | translate }}</p>
        @if (connectivity.isServerUnreachable()) {
          <p class="offline-cash-error">{{ 'OFFLINE.CANNOT_SELL_OFFLINE' | translate }}</p>
        }
      } @else if ((cacheProducts().length === 0)) {
        <p class="offline-cash-error">{{ 'OFFLINE.NO_PRODUCT_CACHE' | translate }}</p>
        @if (connectivity.isServerUnreachable()) {
          <p class="offline-cash-error">{{ 'OFFLINE.CANNOT_SELL_OFFLINE' | translate }}</p>
        }
        @if (connectivity.isServerReachable()) {
          <button type="button" class="btn btn-secondary btn-sm" (click)="refreshCache()">
            {{ 'OFFLINE.REFRESH_CACHE' | translate }}
          </button>
        }
      } @else {
        <div class="offline-cash-form">
          <label>
            <span>{{ 'OFFLINE.PRODUCT' | translate }}</span>
            <select [(ngModel)]="productId">
              <option [ngValue]="null">{{ 'OFFLINE.SELECT_PRODUCT' | translate }}</option>
              @for (p of cacheProducts(); track p.id) {
                <option [ngValue]="p.id">{{ p.name }} ({{ formatPrice(p.price_cents) }})</option>
              }
            </select>
          </label>
          <label>
            <span>{{ 'OFFLINE.QTY' | translate }}</span>
            <input type="number" min="1" max="99" [(ngModel)]="quantity" />
          </label>
          <label>
            <span>{{ 'OFFLINE.CUSTOMER' | translate }}</span>
            <input type="text" [(ngModel)]="customerName" [placeholder]="'OFFLINE.CUSTOMER_PH' | translate" />
          </label>
          <label>
            <span>{{ 'OFFLINE.PAYMENT' | translate }}</span>
            <select [(ngModel)]="paymentIntent">
              <option value="cash">{{ 'OFFLINE.PAYMENT_CASH' | translate }}</option>
              <option value="card">{{ 'OFFLINE.PAYMENT_CARD_DEFERRED' | translate }}</option>
            </select>
          </label>
          <button
            type="button"
            class="btn btn-primary"
            [disabled]="!canSubmit() || submitting()"
            (click)="submit()"
          >
            {{ submitLabelKey() | translate }}
          </button>
        </div>
      }
      @if (messageKey()) {
        <p class="offline-cash-msg" role="status">{{ messageKey()! | translate }}</p>
      }

      @if (summary().total > 0) {
        <div class="offline-queue-summary">
          <h3>{{ 'OFFLINE.QUEUE_TITLE' | translate }}</h3>
          <dl>
            <div><dt>{{ 'OFFLINE.QUEUE_TOTAL' | translate }}</dt><dd>{{ summary().total }}</dd></div>
            <div><dt>{{ 'OFFLINE.QUEUE_PENDING' | translate }}</dt><dd>{{ summary().pending }}</dd></div>
            <div><dt>{{ 'OFFLINE.QUEUE_SYNCING' | translate }}</dt><dd>{{ summary().syncing }}</dd></div>
            <div><dt>{{ 'OFFLINE.QUEUE_FAILED' | translate }}</dt><dd>{{ summary().failed }}</dd></div>
            <div>
              <dt>{{ 'OFFLINE.QUEUE_OLDEST' | translate }}</dt>
              <dd>{{ oldestLabel() || ('OFFLINE.QUEUE_NONE' | translate) }}</dd>
            </div>
            <div>
              <dt>{{ 'OFFLINE.QUEUE_LAST_SYNC' | translate }}</dt>
              <dd>{{ lastSyncLabel() || ('OFFLINE.QUEUE_NEVER' | translate) }}</dd>
            </div>
          </dl>
          <p class="offline-queue-warning" role="note">
            {{ 'OFFLINE.QUEUE_STORAGE_WARNING' | translate }}
          </p>
        </div>

        <table class="offline-queue-table">
          <thead>
            <tr>
              <th>{{ 'OFFLINE.QUEUE_REF' | translate }}</th>
              <th>{{ 'OFFLINE.QUEUE_CREATED_DEVICE' | translate }}</th>
              <th>{{ 'OFFLINE.QUEUE_TYPE' | translate }}</th>
              <th>{{ 'OFFLINE.QUEUE_AMOUNT' | translate }}</th>
              <th>{{ 'OFFLINE.QUEUE_STATUS' | translate }}</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            @for (q of rows(); track q.idempotency_key) {
              <tr [class]="'st-' + q.status">
                <td class="mono">{{ shortRef(q) }}</td>
                <td>{{ createdLabel(q) }}</td>
                <td>{{ q.payment_intent === 'card' ? ('OFFLINE.PAYMENT_CARD_DEFERRED' | translate) : ('OFFLINE.PAYMENT_CASH' | translate) }}</td>
                <td>
                  @if (q.amount_cents != null) {
                    {{ formatPrice(q.amount_cents!) }}
                  } @else {
                    —
                  }
                  @if (q.status !== 'synced') {
                    <span class="muted">({{ 'OFFLINE.QUEUE_AMOUNT_PENDING' | translate }})</span>
                  }
                </td>
                <td>
                  {{ statusKey(q.status) | translate }}
                  @if (q.order_id) { <span class="muted">#{{ q.order_id }}</span> }
                  @if (q.needs_payment) { <span class="muted">· {{ 'OFFLINE.NEEDS_CARD' | translate }}</span> }
                  @if (errorLabel(q); as err) {
                    <div class="offline-queue-error">{{ err.key ? (err.key | translate) : err.text }}</div>
                  }
                </td>
                <td class="actions">
                  @if (q.status === 'failed' || q.status === 'auth_required') {
                    <button
                      type="button"
                      class="btn btn-secondary btn-sm"
                      [disabled]="retrying() === q.idempotency_key"
                      (click)="retry(q.idempotency_key)"
                    >
                      {{ 'OFFLINE.RETRY' | translate }}
                    </button>
                    <button
                      type="button"
                      class="btn btn-danger btn-sm"
                      (click)="discard(q.idempotency_key)"
                    >
                      {{ discardArmed() === q.idempotency_key ? ('OFFLINE.DISCARD_CONFIRM' | translate) : ('OFFLINE.DISCARD' | translate) }}
                    </button>
                  }
                </td>
              </tr>
            }
          </tbody>
        </table>
      }
    </section>
  `,
  changeDetection: ChangeDetectionStrategy.Eager,
  styles: `
    .offline-cash {
      margin-bottom: 1rem;
      padding: 0.75rem 1rem;
      border: 1px solid var(--color-border, #e5e7eb);
      border-radius: 6px;
      background: var(--color-surface, #fff);
    }
    .offline-cash--warn {
      border-color: #d97706;
      background: #fffbeb;
    }
    .offline-cash-head {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.5rem 0.75rem;
    }
    .offline-cash-head h2 {
      margin: 0;
      font-size: 1rem;
      font-weight: 600;
    }
    .offline-status {
      font-size: 0.75rem;
      font-weight: 600;
      padding: 0.15rem 0.5rem;
      border-radius: 4px;
    }
    .offline-status--ok {
      background: #d1fae5;
      color: #065f46;
    }
    .offline-status--warn {
      background: #fef3c7;
      color: #92400e;
    }
    .offline-status--bad {
      background: #fee2e2;
      color: #991b1b;
    }
    .offline-cash-hint {
      margin: 0.35rem 0 0.35rem;
      font-size: 0.8125rem;
      color: var(--color-text-muted, #6b7280);
    }
    .offline-cash-hint--secondary {
      margin-top: 0;
      margin-bottom: 0.35rem;
    }
    .offline-cache-meta {
      margin: 0 0 0.35rem;
      font-size: 0.75rem;
      color: var(--color-text-muted, #6b7280);
    }
    .offline-cache-stale {
      margin: 0 0 0.5rem;
      font-size: 0.75rem;
      color: #92400e;
    }
    .offline-cash-error {
      color: #991b1b;
      font-size: 0.875rem;
      margin: 0 0 0.5rem;
    }
    .offline-cash-form {
      display: flex;
      flex-wrap: wrap;
      gap: 0.75rem;
      align-items: flex-end;
    }
    .offline-cash-form label {
      display: flex;
      flex-direction: column;
      gap: 0.25rem;
      font-size: 0.75rem;
    }
    .offline-cash-form select,
    .offline-cash-form input[type='text'],
    .offline-cash-form input[type='number'] {
      min-width: 8rem;
      padding: 0.35rem 0.5rem;
      border: 1px solid var(--color-border, #d1d5db);
      border-radius: 4px;
    }
    .offline-cash-msg {
      margin: 0.5rem 0 0;
      font-size: 0.875rem;
      color: #065f46;
    }
    .offline-queue-summary {
      margin-top: 0.75rem;
      padding-top: 0.5rem;
      border-top: 1px solid var(--color-border, #e5e7eb);
    }
    .offline-queue-summary h3 {
      margin: 0 0 0.4rem;
      font-size: 0.875rem;
      font-weight: 600;
    }
    .offline-queue-warning {
      margin: 0.5rem 0 0;
      font-size: 0.8rem;
      color: #92400e;
    }
    .offline-queue-summary dl {
      display: flex;
      flex-wrap: wrap;
      gap: 0.35rem 1.25rem;
      margin: 0;      font-size: 0.75rem;
    }
    .offline-queue-summary dl > div {
      display: flex;
      gap: 0.35rem;
    }
    .offline-queue-summary dt {
      color: var(--color-text-muted, #6b7280);
    }
    .offline-queue-summary dd {
      margin: 0;
      font-weight: 600;
    }
    .offline-queue-table {
      width: 100%;
      margin-top: 0.5rem;
      border-collapse: collapse;
      font-size: 0.75rem;
    }
    .offline-queue-table th {
      text-align: left;
      font-weight: 600;
      color: var(--color-text-muted, #6b7280);
      padding: 0.25rem 0.4rem;
      border-bottom: 1px solid var(--color-border, #e5e7eb);
    }
    .offline-queue-table td {
      padding: 0.35rem 0.4rem;
      vertical-align: top;
      border-bottom: 1px solid var(--color-border, #f3f4f6);
    }
    .offline-queue-table .mono {
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    }
    .offline-queue-table .muted {
      color: var(--color-text-muted, #6b7280);
      font-weight: 400;
    }
    .offline-queue-table .actions {
      white-space: nowrap;
      text-align: right;
    }
    .offline-queue-table .actions .btn + .btn {
      margin-left: 0.35rem;
    }
    .offline-queue-table .st-failed .offline-queue-error,
    .offline-queue-table .st-auth_required .offline-queue-error {
      color: #991b1b;
    }
    .offline-queue-table .st-synced td {
      color: #065f46;
    }
    .btn-sm {
      font-size: 0.8125rem;
      padding: 0.25rem 0.5rem;
      min-height: 2rem;
    }
  `,
})
export class OfflineCashSaleComponent implements OnInit {
  readonly connectivity = inject(ConnectivityService);
  readonly queue = inject(OfflineOrderQueueService);
  private readonly permissions = inject(PermissionService);
  private readonly api = inject(ApiService);

  productId: number | null = null;
  quantity = 1;
  customerName = '';
  paymentIntent: OfflinePaymentIntent = 'cash';
  readonly submitting = signal(false);
  readonly messageKey = signal<string | null>(null);
  readonly retrying = signal<string | null>(null);
  readonly discardArmed = signal<string | null>(null);

  readonly summary = computed(() => this.queue.summary());
  readonly cacheProducts = computed(() => this.queue.cache()?.products ?? []);
  readonly hasTakeAway = computed(() => !!this.queue.cache()?.take_away_table);
  /** Newest first: the sale just queued is the one staff look for. */
  readonly rows = computed(() => [...this.queue.queue()].reverse());
  readonly oldestLabel = computed(() => this.formatAge(this.summary().oldestPendingAgeMs));
  readonly lastSyncLabel = computed(() => {
    const at = this.queue.lastSyncAt();
    if (!at) return null;
    return this.formatClock(at);
  });
  readonly cacheUpdatedLabel = computed(() => {
    const raw = this.queue.cache()?.updated_at;
    if (!raw) return null;
    const t = Date.parse(raw);
    if (!Number.isFinite(t)) return null;
    return this.formatClock(t);
  });

  ngOnInit(): void {
    if (!this.canUse()) return;
    this.queue.refreshCacheFromServer();
  }

  canUse(): boolean {
    const u = this.api.getCurrentUser();
    return (
      this.permissions.hasPermission(u, 'order:update_status') &&
      this.permissions.hasPermission(u, 'order:mark_paid')
    );
  }

  canSubmit(): boolean {
    return this.canUse() && this.productId != null && this.quantity >= 1 && this.hasTakeAway();
  }

  submitLabelKey(): string {
    const online = this.connectivity.isOnline();
    if (this.paymentIntent === 'card') {
      return online ? 'OFFLINE.RECORD_CARD' : 'OFFLINE.QUEUE_CARD';
    }
    return online ? 'OFFLINE.RECORD_CASH' : 'OFFLINE.QUEUE_CASH';
  }

  refreshCache(): void {
    this.queue.refreshCacheFromServer();
  }

  formatPrice(cents: number): string {
    return (cents / 100).toFixed(2);
  }

  /** Local reference: a short handle staff can match to the receipt pad. */
  shortRef(q: OfflineCashQueueItem): string {
    return q.idempotency_key.slice(-6).toUpperCase();
  }

  /** Device clock, labelled as such in the column header (server time wins). */
  createdLabel(q: OfflineCashQueueItem): string {
    const t = Date.parse(q.client_created_at);
    return Number.isFinite(t) ? this.formatClock(t) : q.client_created_at;
  }

  statusKey(status: OfflineQueueStatus): string {
    switch (status) {
      case 'synced':
        return 'OFFLINE.QUEUE_STATUS_SYNCED';
      case 'syncing':
        return 'OFFLINE.QUEUE_STATUS_SYNCING';
      case 'failed':
        return 'OFFLINE.QUEUE_STATUS_FAILED';
      case 'auth_required':
        return 'OFFLINE.QUEUE_STATUS_AUTH';
      default:
        return 'OFFLINE.QUEUE_STATUS_PENDING';
    }
  }

  /** Known server codes become translated text; anything else is shown as-is. */
  errorLabel(q: OfflineCashQueueItem): { key?: string; text?: string } | null {
    if (!q.error) return null;
    const known: Record<string, string> = {
      auth_required: 'OFFLINE.QUEUE_ERR_AUTH',
      tenant_mismatch: 'OFFLINE.QUEUE_ERR_TENANT',
      invalid_payload: 'OFFLINE.QUEUE_ERR_INVALID',
      sync_failed: 'OFFLINE.QUEUE_ERR_NETWORK',
    };
    const key = known[q.error];
    return key ? { key } : { text: q.error };
  }

  async retry(key: string): Promise<void> {
    if (this.retrying() === key) return;
    this.retrying.set(key);
    try {
      await this.queue.retryItem(key);
    } finally {
      this.retrying.set(null);
    }
  }

  /** Two taps to delete: no native dialog, works on a touch terminal. */
  async discard(key: string): Promise<void> {
    if (this.discardArmed() !== key) {
      this.discardArmed.set(key);
      return;
    }
    this.discardArmed.set(null);
    await this.queue.discardItem(key);
  }

  async submit(): Promise<void> {
    if (!this.canSubmit() || this.productId == null || this.submitting()) return;
    this.submitting.set(true);
    this.messageKey.set(null);
    const item = await this.queue.enqueueCashSale({
      productId: this.productId,
      quantity: this.quantity,
      customerName: this.customerName,
      paymentIntent: this.paymentIntent,
    });
    this.submitting.set(false);
    if (!item) {
      this.messageKey.set('OFFLINE.ENQUEUE_FAILED');
      return;
    }
    if (this.queue.storageError()) {
      this.messageKey.set('OFFLINE.STORAGE_ERROR');
      return;
    }
    if (this.paymentIntent === 'card') {
      this.messageKey.set(
        this.connectivity.isOnline() ? 'OFFLINE.QUEUED_CARD_ONLINE' : 'OFFLINE.QUEUED_CARD_OFFLINE'
      );
    } else {
      this.messageKey.set(
        this.connectivity.isOnline() ? 'OFFLINE.QUEUED_ONLINE' : 'OFFLINE.QUEUED_OFFLINE'
      );
    }
    this.quantity = 1;
    this.customerName = '';
  }

  private formatClock(ms: number): string {
    try {
      return new Date(ms).toLocaleString();
    } catch {
      return new Date(ms).toISOString();
    }
  }

  private formatAge(ms: number | null): string | null {
    if (ms == null || !Number.isFinite(ms)) return null;
    const minutes = Math.floor(ms / 60_000);
    if (minutes < 1) return 'just now';
    if (minutes < 60) return `${minutes} min`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours} h`;
    return `${Math.floor(hours / 24)} d`;
  }
}
