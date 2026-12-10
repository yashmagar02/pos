"""Server-side WAN reachability probe (M9.1.1).

One detector, used by ``GET /system/capabilities`` and by every payment path
that makes an external provider API call. Keeping a single implementation
means the capability document and the payment gate can never disagree.

Rules (see docs/architecture/india-pos/OFFLINE_ARCHITECTURE.md):

* Only allowlisted HTTPS endpoints - no user-supplied URLs (no SSRF surface).
* Bounded timeout so a dark WAN cannot hang a request.
* Result cached briefly: the probe costs up to ``timeout * len(urls)`` seconds.
"""

from __future__ import annotations

import time
import urllib.request

#: Allowlisted, non-tracking DNS-over-HTTPS resolvers.
WAN_PROBE_URLS: tuple[str, ...] = (
    "https://dns.google/resolve?name=example.com&type=A",
    "https://cloudflare-dns.com/dns-query?name=example.com&type=A",
)

#: Per-request socket timeout, in seconds.
WAN_PROBE_TIMEOUT_SECONDS = 3.0

#: How long a probe result is reused before probing again.
WAN_PROBE_CACHE_SECONDS = 10.0

_cache: tuple[float, bool] | None = None


def reset_cache() -> None:
    """Drop the cached result (tests, or after a connectivity event)."""
    global _cache
    _cache = None


def wan_reachable(
    *,
    timeout: float = WAN_PROBE_TIMEOUT_SECONDS,
    max_age: float = WAN_PROBE_CACHE_SECONDS,
) -> bool:
    """Return True when an allowlisted external endpoint answers within ``timeout``."""
    global _cache
    now = time.monotonic()
    if _cache is not None and now - _cache[0] < max_age:
        return _cache[1]

    reachable = False
    for url in WAN_PROBE_URLS:
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/dns-json"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - allowlisted
                if resp.status == 200:
                    reachable = True
                    break
        except Exception:
            continue

    _cache = (now, reachable)
    return reachable
