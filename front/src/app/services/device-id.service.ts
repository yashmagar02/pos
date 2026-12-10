/**
 * Stable per-installation device id (M9.2).
 *
 * Random UUID, generated once and kept in localStorage. It is *metadata* for
 * support and audit only: the idempotency key stays the UUID assigned to each
 * queued sale. Never used as a fingerprint and never sent to a third party.
 */

const DEVICE_ID_KEY = 'pos_device_id_v1';

function generate(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `dev-${crypto.randomUUID().replace(/-/g, '')}`;
  }
  return `dev-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
}

export function getDeviceId(): string {
  try {
    const existing = localStorage.getItem(DEVICE_ID_KEY);
    if (existing && /^[A-Za-z0-9-]{8,64}$/.test(existing)) return existing;
    const id = generate();
    localStorage.setItem(DEVICE_ID_KEY, id);
    return id;
  } catch {
    // Private mode / storage blocked: unstable id, but it is only metadata.
    return generate();
  }
}
