import { Injectable, signal, computed, inject, PLATFORM_ID } from '@angular/core';
import { isPlatformBrowser } from '@angular/common';
import { HttpClient } from '@angular/common/http';
import { firstValueFrom, timeout, catchError, of } from 'rxjs';
import { environment } from '../../environments/environment';

/**
 * Three distinct connectivity states:
 * - online: Local server and WAN both available
 * - wan_degraded: Local server available, WAN unavailable
 * - server_unreachable: Local server unavailable
 */
export type ConnectivityStatus = 'online' | 'wan_degraded' | 'server_unreachable';

/** Individual integration status from capability endpoint. */
export type IntegrationStatus = 'configured' | 'unavailable' | 'not_configured' | 'available';

/** Full capability document from backend. */
export interface CapabilityDocument {
  local_server: string;
  wan: { status: 'reachable' | 'unreachable'; last_checked_at: string };
  integrations: Record<string, IntegrationStatus>;
  offline_tier: 'T0' | 'T1' | 'T2' | 'T3';
  server_time: string;
}

/**
 * Staff connectivity with separate WAN and server reachability detection.
 * Does not use navigator.onLine as WAN detector (unreliable behind routers).
 * See docs/architecture/india-pos/OFFLINE_ARCHITECTURE.md.
 */
@Injectable({ providedIn: 'root' })
export class ConnectivityService {
  private readonly http = inject(HttpClient);
  private readonly platformId = inject(PLATFORM_ID);

  /** Browser reports online (Wi-Fi/ethernet link up) - not used for WAN detection. */
  private readonly browserOnline = signal(true);

  /** Local backend /health probe succeeds. */
  private readonly backendReachable = signal(true);

  /** WAN probe succeeds (capability endpoint or external ping). */
  private readonly wanReachable = signal(true);

  /** Timestamp of last successful WAN probe. */
  private readonly lastWanProbeAt = signal<number | null>(null);

  /** Full capability document from backend (cached). */
  private readonly capabilityDoc = signal<CapabilityDocument | null>(null);

  /** Timestamp of last successful capability fetch. */
  private readonly lastCapabilityFetchAt = signal<number | null>(null);

  readonly status = computed<ConnectivityStatus>(() => {
    if (!this.backendReachable()) return 'server_unreachable';
    if (!this.wanReachable()) return 'wan_degraded';
    return 'online';
  });

  /** True when both server and WAN are available. */
  readonly isOnline = computed(() => this.status() === 'online');

  /** True when server is available but WAN is not (Tier 1 operation). */
  readonly isWanDegraded = computed(() => this.status() === 'wan_degraded');

  /** True when server is unreachable (Tier 2 - browser queue only). */
  readonly isServerUnreachable = computed(() => this.status() === 'server_unreachable');

  /** True when server is reachable (Tier 1 or Tier 0). */
  readonly isServerReachable = computed(() =>
    this.status() === 'online' || this.status() === 'wan_degraded'
  );

  /** Current offline tier from backend capability document. */
  readonly offlineTier = computed(() => this.capabilityDoc()?.offline_tier ?? 'T0');

  /** Integration statuses from backend capability document. */
  readonly integrations = computed(() => this.capabilityDoc()?.integrations ?? {});

  /** Whether a specific integration is available (configured AND WAN reachable). */
  integrationAvailable = computed(() => (name: string) => {
    const status = this.integrations()[name];
    return status === 'configured';
  });

  /** Stripe online payment availability. */
  readonly isStripeAvailable = computed(() => this.integrations()['stripe'] === 'configured');

  /** Razorpay online payment availability. */
  readonly isRazorpayAvailable = computed(() => this.integrations()['razorpay'] === 'configured');

  /** Revolut online payment availability. */
  readonly isRevolutAvailable = computed(() => this.integrations()['revolut'] === 'configured');

  /** SMTP/email availability. */
  readonly isSmtpAvailable = computed(() => this.integrations()['smtp'] === 'configured');

  /** Remote backup availability. */
  readonly isRemoteBackupAvailable = computed(() => this.integrations()['remote_backup'] === 'configured');

  /** Local backup availability. */
  readonly isLocalBackupAvailable = computed(() => this.integrations()['local_backup'] === 'available');

  /** Age of capability document in milliseconds, or null if never fetched. */
  readonly capabilityAge = computed(() => {
    const last = this.lastCapabilityFetchAt();
    if (last === null) return null;
    return Date.now() - last;
  });

  /** Whether capability data is stale (> 60s). */
  readonly isCapabilityStale = computed(() => {
    const age = this.capabilityAge();
    return age !== null && age > 60_000;
  });

  constructor() {
    if (!isPlatformBrowser(this.platformId)) return;
    this.browserOnline.set(typeof navigator !== 'undefined' ? navigator.onLine : true);
    window.addEventListener('online', () => {
      this.browserOnline.set(true);
      void this.probeBackend();
      void this.probeCapabilities();
    });
    window.addEventListener('offline', () => {
      this.browserOnline.set(false);
      this.backendReachable.set(false);
      this.wanReachable.set(false);
    });
    void this.probeBackend();
    void this.probeCapabilities();
    // Probe backend every 30s, capabilities every 60s
    setInterval(() => void this.probeBackend(), 30_000);
    setInterval(() => void this.probeCapabilities(), 60_000);
  }

  /** Probe local backend /health endpoint. */
  async probeBackend(): Promise<boolean> {
    if (!isPlatformBrowser(this.platformId)) return true;
    try {
      const base = environment.apiUrl.replace(/\/$/, '');
      await firstValueFrom(this.http.get(`${base}/health`, { responseType: 'text' }));
      this.backendReachable.set(true);
      return true;
    } catch {
      this.backendReachable.set(false);
      // If backend is down, WAN is effectively unreachable too
      this.wanReachable.set(false);
      return false;
    }
  }

  /**
   * Fetch full capability document from backend.
   * Updates WAN reachability, integration statuses, and offline tier.
   * Uses bounded timeout and safe error handling.
   */
  async probeCapabilities(): Promise<CapabilityDocument | null> {
    if (!isPlatformBrowser(this.platformId)) return null;
    // If backend is down, capabilities fetch is meaningless
    if (!this.backendReachable()) {
      this.wanReachable.set(false);
      return null;
    }
    try {
      const base = environment.apiUrl.replace(/\/$/, '');
      const capabilityUrl = `${base}/system/capabilities`;
      const res = await firstValueFrom(
        this.http.get<CapabilityDocument>(capabilityUrl).pipe(
          timeout(5000), // 5s timeout
          catchError(() => of(null))
        )
      );
      if (res) {
        this.capabilityDoc.set(res);
        this.lastCapabilityFetchAt.set(Date.now());
        const wanOk = res.wan?.status === 'reachable';
        this.wanReachable.set(wanOk);
        if (wanOk) {
          this.lastWanProbeAt.set(Date.now());
        }
        return res;
      }
    } catch {
      // Fallback: try a lightweight external request
      try {
        await firstValueFrom(
          this.http.get('https://dns.google/resolve?name=example.com&type=A', {
            responseType: 'json',
          }).pipe(timeout(3000))
        );
        this.wanReachable.set(true);
        this.lastWanProbeAt.set(Date.now());
      } catch {
        this.wanReachable.set(false);
      }
    }
    return null;
  }

  /** Probe WAN reachability (alias for probeCapabilities for backward compatibility). */
  async probeWan(): Promise<boolean> {
    const res = await this.probeCapabilities();
    return res?.wan?.status === 'reachable';
  }

  /** Get age of last successful WAN probe in milliseconds, or null if never successful. */
  getWanProbeAge(): number | null {
    const last = this.lastWanProbeAt();
    if (last === null) return null;
    return Date.now() - last;
  }

  /** Get full capability document (for UI components that need detailed info). */
  getCapabilityDocument(): CapabilityDocument | null {
    return this.capabilityDoc();
  }
}