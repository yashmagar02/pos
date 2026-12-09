import { Injectable, signal, computed, inject, PLATFORM_ID } from '@angular/core';
import { isPlatformBrowser } from '@angular/common';
import { HttpClient } from '@angular/common/http';
import { firstValueFrom } from 'rxjs';
import { environment } from '../../environments/environment';

/**
 * Three distinct connectivity states:
 * - online: Local server and WAN both available
 * - wan_degraded: Local server available, WAN unavailable
 * - server_unreachable: Local server unavailable
 */
export type ConnectivityStatus = 'online' | 'wan_degraded' | 'server_unreachable';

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

  constructor() {
    if (!isPlatformBrowser(this.platformId)) return;
    this.browserOnline.set(typeof navigator !== 'undefined' ? navigator.onLine : true);
    window.addEventListener('online', () => {
      this.browserOnline.set(true);
      void this.probeBackend();
      void this.probeWan();
    });
    window.addEventListener('offline', () => {
      this.browserOnline.set(false);
      this.backendReachable.set(false);
      this.wanReachable.set(false);
    });
    void this.probeBackend();
    void this.probeWan();
    // Probe backend every 30s, WAN every 60s (less aggressive)
    setInterval(() => void this.probeBackend(), 30_000);
    setInterval(() => void this.probeWan(), 60_000);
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
   * Probe WAN reachability via capability endpoint.
   * Falls back to a lightweight external ping if capability endpoint unavailable.
   * Does NOT use navigator.onLine.
   */
  async probeWan(): Promise<boolean> {
    if (!isPlatformBrowser(this.platformId)) return true;
    // If backend is down, WAN probe is meaningless
    if (!this.backendReachable()) {
      this.wanReachable.set(false);
      return false;
    }
    try {
      const base = environment.apiUrl.replace(/\/$/, '');
      // Use capability endpoint if available, otherwise fallback to a known external host
      const capabilityUrl = `${base}/system/capabilities`;
      const res = await firstValueFrom(
        this.http.get<{ wan?: { status: string } }>(capabilityUrl, {
          responseType: 'json',
          // Short timeout for WAN probe
        })
      );
      const wanOk = res?.wan?.status === 'reachable';
      this.wanReachable.set(wanOk);
      if (wanOk) {
        this.lastWanProbeAt.set(Date.now());
      }
      return wanOk;
    } catch {
      // Fallback: try a lightweight external request (e.g., Google DNS over HTTPS)
      try {
        await firstValueFrom(
          this.http.get('https://dns.google/resolve?name=example.com&type=A', {
            responseType: 'json',
          })
        );
        this.wanReachable.set(true);
        this.lastWanProbeAt.set(Date.now());
        return true;
      } catch {
        this.wanReachable.set(false);
        return false;
      }
    }
  }

  /** Get age of last successful WAN probe in milliseconds, or null if never successful. */
  getWanProbeAge(): number | null {
    const last = this.lastWanProbeAt();
    if (last === null) return null;
    return Date.now() - last;
  }
}