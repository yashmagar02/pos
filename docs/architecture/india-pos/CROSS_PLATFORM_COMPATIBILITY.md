# India POS - Cross-Platform Compatibility Matrix

**Branch:** `india-pos-development`
**Purpose:** state exactly where the POS runs, what was executed as a real
runtime test, and what is only assumed from portability.
**Companion evidence:** `WINDOWS_ACCEPTANCE_TEST_REPORT.md`,
`MOBILE_TABLET_COMPATIBILITY.md`, `PRINTER_HARDWARE_ACCEPTANCE_CHECKLIST.md`,
`LOCAL_DEPLOYMENT.md`.

## Evidence labels used everywhere

| Label | Meaning |
|-------|---------|
| **Verified on Windows** | Executed end-to-end on Windows 11 + Docker Desktop (WSL2) in this repo |
| **Verified on Linux CI** | Executed in GitHub Actions `ubuntu-latest` against the same images |
| **Verified on macOS** | Executed on macOS hardware; **none yet** |
| **Verified on hardware** | Executed on the physical printer/tablet; **none yet** |
| **Unit-tested / simulated** | Code path covered by tests or a synthetic check, not a real device |
| **Not tested** | No evidence |

Docker Compose portability is **not** evidence of OS compatibility. Only the
runtime rows below count.

---

## A. Server-hosting platforms

The server is one Docker Compose stack (`docker-compose.yml` +
`docker-compose.local.yml`): PostgreSQL, Redis, FastAPI backend, WebSocket
bridge, nginx-served Angular build, HAProxy with local TLS, print agent.

| Platform | Server hosting | Evidence | Notes |
|----------|----------------|----------|-------|
| Windows 11 (Docker Desktop, WSL2 backend) | **Supported** | **Verified on Windows** (clean install, migrations on virgin DB, TLS, HTTPS, print-agent heartbeat, backup/restore, update rollback) | Primary acceptance host. Requires WSL2, virtualization enabled, Compose v2.24+. Docker Desktop must run for the POS to be up. |
| Windows 10 22H2+ (Docker Desktop) | **Supported** | Not tested (same stack as Windows 11; no Windows 10 host available) | WSL2 backend required. Docker Desktop currently supports Windows 10 22H2+ only. |
| Ubuntu 22.04 / 24.04 LTS | **Supported** | **Verified on Linux CI** (backend tests, migrations, print-agent image, frontend build); clean-host install **not executed** | `install-local.sh` targets Ubuntu 24.04 and installs Docker/mkcert/age. |
| Debian 12+ / other systemd Linux with Docker Engine + Compose v2 | **Best effort** | Not tested | Only Ubuntu-specific step is the OS check in `install-local.sh` (it warns and asks to continue). |
| Fedora / RHEL / Rocky | Best effort | Not tested | Docker Engine installation steps differ; install Docker manually, then use the same Compose files. |
| macOS 13+ (Docker Desktop, Apple Silicon or Intel) | **Supported with limits** | **Not tested on macOS**; Linux images build in CI, and a macOS CI job checks Python/translation/script consistency | No native installer. Use the same Compose files plus a shell wrapper derived from `pos-local.ps1`/`install-local.sh`. Docker Desktop must run. |
| Android / iOS / iPadOS | **Not a server** | Not tested | Mobile devices are clients only (section B). They cannot host PostgreSQL/Redis/the backend stack. |
| Raspberry Pi / ARM64 Linux | Not tested | Not tested | No ARM64 images are published; `docker compose build` on the device is untested. Do not quote as supported. |

### Server prerequisites (all desktop OSes)

| Requirement | Windows | Linux | macOS |
|-------------|---------|-------|-------|
| Container runtime | Docker Desktop 4.x with WSL2 backend | Docker Engine 24+ | Docker Desktop 4.x |
| Compose | v2.24+ (the `!reset` / `!override` overrides need it) | v2.24+ | v2.24+ |
| CPU/RAM | 4 cores, 8 GB (16 GB comfortable), virtualization on in BIOS | same | same |
| Disk | 256 GB SSD; Docker images ~5 GB | same | same |
| Python 3 | Required only for secret generation (install script) | distro python3 | python3 |
| Git | Required for `update` (checkout + rollback) | required | required |
| TLS | Generated with OpenSSL **in a container** (no host mkcert needed) | mkcert installed by the installer | OpenSSL in container |
| Hostname | `pos.local` must resolve to the server on clients (router DNS or per-device hosts file) | same | same |

### Host-specific OS behaviours that are real risks

| Behaviour | Impact | Mitigation |
|-----------|--------|-----------|
| Docker Desktop is a user application, not a service | After a host reboot the POS does not come back until someone logs in and starts Docker Desktop | Documented; enable Docker Desktop "Start Docker Desktop when you sign in" and Windows automatic login on a dedicated POS server. Not automated by this repository. |
| Windows Fast Startup / sleep | Containers pause; tablets lose the session | Disable sleep on the server; use a UPS |
| Windows Firewall | Ports 80/443 blocked on the Private profile | `New-NetFirewallRule` documented in `LOCAL_DEPLOYMENT.md` and printed by `pos-local.ps1 install` |
| Docker Desktop WSL2 NAT | LAN devices can reach published ports; container-to-LAN printer access goes through NAT | Printers are reached from the print-agent container; verify with the reachability row in the health check |
| File ownership on bind mounts | Windows has no UID/GID; container user `1000:1000` still reads/writes `config.env` and `back/uploads` through Docker Desktop's mount layer | Verified on Windows during acceptance (`config.env` read, uploads writable) |
| `chmod 600` | Ignored on Windows filesystems | Documented; NTFS ACLs are the real control. `certs/ca-key.pem` must stay on the server. |
| Docker Desktop licence | Paid subscription for larger companies | Commercial licensing is the customer's responsibility; a Linux server avoids it |
| macOS file sharing | Bind mounts inside Docker Desktop VM are slower | Acceptable for uploads/config; database lives in a named volume |

---

## B. Browser / PWA client platforms

The client is the Angular build served over HTTPS. No native app is shipped.

| Client | Support | Evidence | Notes |
|--------|---------|----------|-------|
| Chrome / Edge (desktop, Windows/macOS/Linux) | **Supported** | **Verified on Windows** (owner login, key routes, WebSocket) | Primary staff terminal |
| Chrome on Android tablet/phone | **Supported** | Not tested on a physical device | Touch UI, viewport meta present, no manifest → not installable as a PWA |
| Safari on iPadOS / iOS | **Supported with limits** | Not tested on a physical device | Install via "Add to Home Screen" (no manifest/icons); trust the local CA manually |
| Firefox (desktop) | Best effort | Not tested | Same web app; no Firefox-specific test |
| Samsung Internet / other Chromium | Best effort | Not tested | Chromium engine |

Facts established from the code:

- `front/src/index.html` sets `width=device-width, initial-scale=1` (mobile viewport).
- A minimal offline service worker (`front/public/sw-offline-cache.js`, registered
  by `OfflineServiceWorkerService`) provides a network-first app shell; the menu
  cache and queued orders use IndexedDB (`OfflineOrderQueueService`).
- **No web app manifest and no maskable icons are shipped**, so browsers do not
  offer a real "Install app" experience. iOS "Add to Home Screen" works but
  without icon/splash metadata.
- Sessions are cookie/token based over HTTPS; a lost LAN connection shows the
  offline shell but **does not** queue arbitrary API calls.

Detailed workflow-by-workflow assessment: `MOBILE_TABLET_COMPATIBILITY.md`.

---

## C. Hardware and printer integration platforms

| Integration | Where it runs | Support | Evidence |
|-------------|---------------|---------|----------|
| Network thermal printer (ESC/POS, port 9100) | `print-agent` container | Supported | **Unit-tested / simulated**; physical printing **not tested** |
| USB thermal printer | Host USB → container | **Not supported in the Docker deployment** | Not tested; would need host device passthrough and a Windows/Linux driver story |
| Bluetooth printer | — | Not supported | Not tested |
| Cash drawer (printer kick-out, ESC/POS `ESC p`) | print-agent → printer | Code path present, **unverified** | Unit-tested only; see hardware checklist |
| Kitchen/bar display (screen) | Browser | Supported | **Verified on Windows** (route reachable; content not visually validated on a kitchen screen) |
| Barcode scanner (keyboard wedge) | Browser input | Supported by browser, **not tested** | Not tested |
| Weighing scale | — | Not implemented | — |
| Card terminal / Razorpay | External | Not implemented | Out of scope for this milestone |

The print agent is a Linux container on every host OS. That is deliberate: one
print path, one set of tests. The host OS only has to run Docker.

---

## D. Support statement

> The India POS server is supported on Windows 10/11 and macOS through Docker
> Desktop, and on Linux through Docker Engine. The same Compose files and the
> same images are used on every platform. Clients are browsers on desktop,
> Android and iOS/iPadOS. Physical printer compatibility is not yet verified on
> hardware.
>
> Runtime evidence exists for **Windows 11** (full stack) and **Linux CI**
> (tests and image build). macOS and physical devices are **not yet verified**.

---

## E. What would make this a stronger claim

| Gap | Why it matters | Next step |
|-----|----------------|-----------|
| macOS runtime install | Docker Desktop on macOS is only assumed | Run the acceptance checklist on a Mac (CI cannot run Linux containers there) |
| Linux clean-host install | Container compatibility is proven; installer is not | Repeat the Windows checklist on a fresh Ubuntu 24.04 VM |
| Physical second LAN device | LAN access from a tablet is only simulated | Use a phone/tablet on the restaurant Wi-Fi; verify CA trust and login |
| Web app manifest + icons | PWA install is a supported browser feature we do not use | Add `manifest.webmanifest` + icons when the product owner approves artwork |
| Docker Desktop auto-start | Reboot recovery is manual | Document sign-in startup; a Windows service wrapper would be a native installer task |
| ARM64 images | Raspberry Pi / Apple Silicon server builds are unproven | Publish multi-arch images only after an ARM64 acceptance run |
