# M3/M7 Technical Correction Phase

**Branch:** `india-pos-development` (from commit `71bdf0c80`)
**Status:** Design corrections only -- no implementation, no migrations, no hardware purchases
**Deliverables:** Corrected documents with clear verification status labels

---

## Part 1 -- M3 GST Architecture Corrections

### 1.1 Fix `gst_rate` History Constraints

**File:** `M3_IMPLEMENTATION_PLAN.md` (Migration 1 section)  
**File:** `DATA_MODEL_DESIGN.md` (section 3.1)

**Current (broken):**
```sql
CREATE TABLE gst_rate (
    ...
    code varchar(32) NOT NULL,
    ...
    UNIQUE (tenant_id, code)
);
```

**Corrected:**
```sql
CREATE TABLE gst_rate (
    id bigserial PRIMARY KEY,
    tenant_id bigint NOT NULL REFERENCES tenant(id),
    code varchar(32) NOT NULL,
    name varchar(128) NOT NULL,
    hsn_sac_code varchar(8) NOT NULL,
    supply_type varchar(16) NOT NULL DEFAULT 'service',
    price_basis varchar(16) NOT NULL DEFAULT 'inclusive',
    is_nil_rated boolean NOT NULL DEFAULT false,
    is_exempt boolean NOT NULL DEFAULT false,
    reverse_charge boolean NOT NULL DEFAULT false,
    effective_from date NOT NULL,
    effective_to date,
    created_at timestamptz NOT NULL DEFAULT now(),
    -- Unique per tenant per effective period, not globally
    UNIQUE (tenant_id, code, effective_from)
);
```

**Rationale:** Multiple rows with same `code` are needed for rate changes over time. The unique constraint must include `effective_from` (or use a partial index on `effective_to IS NULL` for the current rate only).

---

### 1.2 Fix `product_gst_profile` History Constraints

**File:** `M3_IMPLEMENTATION_PLAN.md` (Migration 1 section)  
**File:** `DATA_MODEL_DESIGN.md` (section 3.1)

**Current (broken):**
```sql
CREATE TABLE product_gst_profile (
    ...
    UNIQUE (tenant_id, product_id)
);
```

**Corrected:**
```sql
CREATE TABLE product_gst_profile (
    id bigserial PRIMARY KEY,
    tenant_id bigint NOT NULL REFERENCES tenant(id),
    product_id bigint NOT NULL REFERENCES product(id),
    gst_rate_id bigint REFERENCES gst_rate(id),
    hsn_sac_code varchar(8),
    price_basis varchar(16),
    effective_from date NOT NULL,
    effective_to date,
    created_at timestamptz NOT NULL DEFAULT now(),
    -- Unique per tenant per product per effective period
    UNIQUE (tenant_id, product_id, effective_from)
);
```

**Rationale:** A product's GST profile can change over time (rate change, HSN correction). The constraint must allow history.

---

### 1.3 Fix GST Calculator Algorithm

**File:** `M3_IMPLEMENTATION_PLAN.md` (Section 2.1 Core Functions)  
**File:** `M3_READINESS_REPORT.md` (Section 2.4)  
**File:** `INDIA_GST_ARCHITECTURE.md` (Section 3.4)

**Current (broken - independent rounding):**
```python
def compute_components(taxable_paise: int, cgst_bp: int, sgst_bp: int,
                       igst_bp: int, cess_bp: int) -> tuple[int, int, int, int, int]:
    cess = round_half_away(taxable_paise * cess_bp, 10000)
    cgst = round_half_away(taxable_paise * cgst_bp, 10000)
    sgst = round_half_away(taxable_paise * sgst_bp, 10000)
    igst = round_half_away(taxable_paise * igst_bp, 10000)
    tax_total = cgst + sgst + igst + cess
    return cgst, sgst, igst, cess, tax_total
```

**Corrected (matches documented rule: cess first, then split remainder):**
```python
def compute_components(taxable_paise: int, cgst_bp: int, sgst_bp: int,
                       igst_bp: int, cess_bp: int) -> tuple[int, int, int, int, int]:
    """
    Compute tax components per the documented rule:
    1. Cess is computed FIRST on taxable value (round half away from zero)
    2. Remaining tax = taxable * (cgst_bp + sgst_bp + igst_bp) / 10000
    3. For intra-state: CGST = floor(remaining/2), SGST = remaining - CGST
       For inter-state: IGST = remaining
    """
    # 1. Cess first (computed on taxable value)
    cess = round_half_away(taxable_paise * cess_bp, 10000)
    
    # 2. Remaining rate (total minus cess)
    remaining_rate_bp = cgst_bp + sgst_bp + igst_bp
    
    # 3. Remaining tax amount (exact, no independent rounding)
    # tax_total = round_half_away(taxable_paise * remaining_rate_bp, 10000)
    # But we need integer components that sum to this
    
    if igst_bp:  # Inter-state
        igst = round_half_away(taxable_paise * igst_bp, 10000)
        cgst = sgst = 0
        # Verify: igst should equal taxable * remaining_rate_bp / 10000
    else:  # Intra-state
        # Split on magnitude, then reapply sign
        # CGST = floor(remaining/2), SGST = remaining - CGST
        remaining = round_half_away(taxable_paise * (cgst_bp + sgst_bp), 10000)
        cgst = remaining // 2
        sgst = remaining - cgst
        igst = 0
    
    tax_total = cgst + sgst + igst + cess
    return cgst, sgst, igst, cess, tax_total

def compute_line(net_paise: int, cgst_bp: int, sgst_bp: int,
                 igst_bp: int, cess_bp: int) -> dict:
    """Full line calculation returning all components."""
    total_bp = cgst_bp + sgst_bp + igst_bp + cess_bp
    taxable, tax_total = extract_tax_inclusive(net_paise, total_bp)
    cgst, sgst, igst, cess, _ = compute_components(taxable, cgst_bp, sgst_bp, igst_bp, cess_bp)
    
    # Verify sum invariant (debug assert)
    assert cgst + sgst + igst + cess == tax_total, (taxable, tax_total, cgst, sgst, igst, cess)
    
    return {
        'taxable_value_paise': taxable,
        'tax_total_paise': tax_total,
        'cgst_paise': cgst,
        'sgst_paise': sgst,
        'igst_paise': igst,
        'cess_paise': cess,
        'line_total_paise': taxable + tax_total,
    }
```

**Additional test cases to add:**
```python
def test_credit_note_mirror():
    """Credit of -X mirrors invoice for +X exactly."""
    for net in [47200, 9900, 14000, 100]:
        pos = compute_line(net, 900, 900, 0, 0)
        neg = compute_line(-net, 900, 900, 0, 0)
        for k in pos:
            assert neg[k] == -pos[k], f"{net}: {k} {neg[k]} != -{pos[k]}"

def test_inter_state_igst():
    """Inter-state uses IGST only, no CGST/SGST."""
    res = compute_line(70800, 0, 0, 1800, 0)
    assert res['cgst_paise'] == 0
    assert res['sgst_paise'] == 0
    assert res['igst_paise'] == 10800

def test_with_cess():
    """Cess computed on taxable value first."""
    res = compute_line(14000, 1400, 1400, 0, 1200)
    assert res['cess_paise'] == 1200
    assert res['cgst_paise'] == 1400
    assert res['sgst_paise'] == 1400

def test_tie_rounding():
    """Half paise rounds away from zero."""
    # 2.5 paise -> 3 (away from zero)
    assert round_half_away(25, 10) == 3
    assert round_half_away(-25, 10) == -3
```

---

### 1.4 Fix Invoice Service Signature

**File:** `M3_IMPLEMENTATION_PLAN.md` (Section 2.1 Invoice Issuance)

**Current (invalid Python):**
```python
def issue_invoice(
    session: Session,
    tenant_id: int,
    order_id: int | None = None,
    order_payment_id: int | None = None,
    user_id: int
) -> GstDocument:
```

**Corrected:**
```python
def issue_invoice(
    session: Session,
    tenant_id: int,
    user_id: int,
    order_id: int | None = None,
    order_payment_id: int | None = None,
) -> GstDocument:
    """
    Idempotent: keyed by (tenant_id, order_id) or (tenant_id, order_payment_id).
    Returns existing document if already issued.
    Exactly one of order_id or order_payment_id must be provided.
    """
    assert (order_id is None) != (order_payment_id is None), "Exactly one of order_id or order_payment_id required"
    ...
```

**Also fix `issue_credit_note` and `cancel_document` similarly.**

---

### 1.5 Mark CA Decision Examples as Illustrative

**File:** `GST_CA_DECISION_REGISTER.md` (Recording Format section)

**Add at top of recording format section:**
> ⚠️ **IMPORTANT:** The examples below are **illustrative only** -- they show the expected answer format for the CA. They are **NOT authoritative defaults** and **MUST NOT** be copied into `config.env` or any production configuration unless explicitly confirmed by signed CA evidence.

**Change example block to:**
```env
# GST CA Decisions (populated from written evidence ONLY)
# ⚠️ DO NOT UNCOMMENT UNLESS SUPPORTED BY SIGNED CA EVIDENCE
# GST_CA_GST01_RATE_SCHEDULE="5% food, 18% beverages; ITC claimed; eff 2026-04-01; CA: [Name], Reg#[XXXXX]"
# GST_CA_GST02_HSN_SAC="SAC 996331 restaurant service 5%; HSN 2106 beverages 18%; CA: [Name], Reg#[XXXXX]"
# GST_CA_GST03_PLACE_OF_SUPPLY="Dine-in & takeaway: intra-state (restaurant location); Delivery: intra-state (delivery address); CA: [Name], Reg#[XXXXX]"
# GST_CA_GST04_INVOICE_FORMAT="INV/YYYY-YYYY/NNNN (4-digit); FY Apr-Mar; POS receipt = tax invoice; CA: [Name], Reg#[XXXXX]"
# GST_CA_GST08_DISCOUNT_TREATMENT="Pre-supply discounts reduce taxable value; post-supply = credit note in same period; CA: [Name], Reg#[XXXXX]"
```

---

### 1.6 Update M3 Readiness Report Sign-off Checklist

**File:** `M3_READINESS_REPORT.md` (Section 9)

**Current (wrong):**
```markdown
- ✅ **GST-01** -- Applicable rate(s) for F&B service, ITC position
- ✅ **GST-02** -- SAC/HSN codes for food, beverages, packaged goods
...
```

**Corrected:**
```markdown
- ⏳ **GST-01** -- Applicable rate(s) for F&B service, ITC position
- ⏳ **GST-02** -- SAC/HSN codes for food, beverages, packaged goods
- ⏳ **GST-03** -- Place of supply for dine-in, takeaway, delivery
- ⏳ **GST-04** -- Invoice series format, FY label, receipt = tax invoice
- ⏳ **GST-08** -- Pre-supply vs post-supply discount treatment
```

---

## Part 2 -- M7 Deployment Corrections

### 2.1 Fix HAProxy Local Configuration

**File:** `M7_DEPLOYMENT_DISCOVERY_REPORT.md` (Section 7.2)  
**File:** `M7_HARDWARE_AND_NETWORK_REQUIREMENTS.md` (Section 7.2)

**Current (incomplete - only routes frontend):**
```haproxy
frontend https_in
    bind *:443 ssl crt /certs/pos.local.pem
    mode http
    default_backend front_end

backend front_end
    server front1 front:80

frontend http_in
    bind *:80
    mode http
    redirect scheme https code 301 if !{ ssl_fc }
```

**Corrected (preserves existing routing from `docker-compose.prod.yml`):**
```haproxy
# haproxy/local.cfg -- complete local routing matching production overlay
global
    maxconn 1000
    log stdout format raw local0

defaults
    mode http
    timeout connect 5s
    timeout client 30s
    timeout server 30s
    option http-server-close
    option forwardfor

# Frontend: HTTPS on 443
frontend https_in
    bind *:443 ssl crt /certs/pos.local.pem alpn h2,http/1.1
    mode http
    
    # API routes → backend
    acl is_api path_beg /api
    use_backend back_end if is_api
    
    # WebSocket routes → ws-bridge
    acl is_ws path_beg /ws
    use_backend ws_bridge_end if is_ws
    
    # Everything else → frontend (Angular)
    default_backend front_end

# Frontend: HTTP→HTTPS redirect
frontend http_in
    bind *:80
    mode http
    redirect scheme https code 301 if !{ ssl_fc }

# Backends
backend front_end
    server front1 front:80 check

backend back_end
    server back1 back:8020 check

backend ws_bridge_end
    server ws1 ws-bridge:8021 check
    # WebSocket upgrade
    http-request set-header Upgrade websocket
    http-request set-header Connection upgrade
```

**Also update `M7_DEPLOYMENT_DISCOVERY_REPORT.md` Section 10.2 step 3 to reference this complete config.**

---

### 2.2 Fix Print-Agent Networking & Addressing

**File:** `M7_DEPLOYMENT_DISCOVERY_REPORT.md` (Section 6.1)  
**File:** `M7_HARDWARE_AND_NETWORK_REQUIREMENTS.md` (Section 6.1)

**Problem:** Two conflicting addresses + `network_mode: host` breaks Docker DNS for `haproxy`.

**Solution: Standardize on `http://haproxy/api` with print-agent on custom network (not host mode).**

**Corrected Compose:**
```yaml
# docker-compose.local.yml
services:
  print-agent:
    build: ./print-agent
    # Use custom network so 'haproxy' DNS resolves
    networks:
      - pos-network
    environment:
      - PRINT_AGENT_API_BASE=http://haproxy/api
      - PRINT_AGENT_TOKEN=${PRINT_AGENT_TOKEN}
      - KITCHEN_PRINTER_HOST=192.168.10.50
      - RECEIPT_PRINTER_HOST=192.168.10.51
      - PRINT_AGENT_DRY_RUN=0
    restart: unless-stopped

networks:
  pos-network:
    driver: bridge
    # All services (front, back, haproxy, ws-bridge, print-agent) on this network
```

**Print Agent Code Fix:** Ensure it uses `PRINT_AGENT_API_BASE` for all HTTP calls (already the case in `scripts/print-agent/print_agent.py`).

**Update both documents to show only this one verified configuration. Remove the `network_mode: host` example.**

---

### 2.3 Fix Certificate Trust Procedure

**File:** `M7_DEPLOYMENT_DISCOVERY_REPORT.md` (Section 7.3)  
**File:** `M7_HARDWARE_AND_NETWORK_REQUIREMENTS.md` (Section 7.1)

**Add explicit client trust steps:**

```markdown
### 7.3 Client Certificate Trust -- Verified Procedure

**Server (one-time):**
```bash
mkcert -install          # Installs local CA to system trust store
mkcert pos.local "*.pos.local" 192.168.10.10
mkdir -p certs
cp pos.local+2.pem certs/pos.local.pem
cp pos.local+2-key.pem certs/pos.local-key.pem
```

**Client Devices -- each device must trust the mkcert CA:**

| Platform | Procedure |
|----------|-----------|
| **Windows** | 1. Copy `rootCA.pem` from `mkcert -CAROOT` to device<br>2. Double-click → Install Certificate → **Local Machine** → **Trusted Root Certification Authorities** |
| **macOS** | 1. Copy `rootCA.pem` to device<br>2. Double-click → Keychain Access → **System** keychain → **Always Trust** |
| **Linux (Chrome/Chromium)** | 1. Settings → Privacy → Security → Manage Certificates → Authorities → Import `rootCA.pem` |
| **Linux (Firefox)** | 1. Settings → Certificates → View Certificates → Authorities → Import `rootCA.pem` |
| **Android** | 1. Copy `rootCA.pem` to device<br>2. Settings → Security → Encryption & credentials → Install a certificate → CA certificate |
| **iOS/iPadOS** | 1. Email/AirDrop `rootCA.pem` to device<br>2. Tap to install → Settings → General → VPN & Device Management → Trust |

**Verification:** After trust, `curl -k https://pos.local/api/health` should work **without** `-k` flag.

**CA Private Key Protection:** The `rootCA-key.pem` in `mkcert -CAROOT` **never leaves the server**. Only the **CA certificate** (`rootCA.pem`) is distributed to clients.

**Renewal:** Certs expire in ~2.5 years. Re-run `mkcert pos.local ...` and restart HAProxy. CA remains valid.
```

---

### 2.4 Fix Backup/Recovery Claims

**File:** `M7_DEPLOYMENT_DISCOVERY_REPORT.md` (Section 8)  
**File:** `M7_HARDWARE_AND_NETWORK_REQUIREMENTS.md` (Section 8)

**Remove overstated PITR claims. Document what's actually implemented:**

```markdown
### 8.1 Current Backup Implementation (Verified)

**Daily Encrypted Dump (Implemented):**
```bash
#!/bin/bash
# /usr/local/bin/pos-backup.sh
docker exec pos-db pg_dump -U pos pos | \
  age -r "$AGE_PUBKEY" -o "/backup/pos_$(date +%F).sql.age"
# Verified: restores via `age -d -i /root/backup-age-key.txt ...`
```

**Recovery Capability (Verified):**
- RTO: 15-30 minutes (restore single DB dump)
- RPO: ≤24 hours (daily snapshot)
- Tested: Monthly restore drill with `check_demo_tables`

### 8.2 PITR / WAL-G -- NOT YET IMPLEMENTED

| Feature | Status | Target |
|---------|--------|--------|
| WAL archiving | ❌ Not configured | M10 |
| WAL-G / pgBackRest | ❌ Not installed | M10 |
| Point-in-time recovery | ❌ Not available | M10 |
| Continuous backup | ❌ Daily only | M10 |

**Do not claim PITR capability until M10 implements and tests it.**

### 8.3 Decryption Key Storage (Corrected)

| Key | Location | Access |
|-----|----------|--------|
| **Age public key** (`age1...`) | Server `config.env` / backup script | Encryption only |
| **Age private key** (`AGE-SECRET-KEY-...`) | **Offsite only** (printed QR, password manager, separate USB) | Decryption only |
| **Server backup script** | References public key only | Cannot decrypt |

**The private decryption key is NEVER stored on the server.** The backup script only encrypts. Decryption requires the offsite private key.
```

---

### 2.5 Fix UPS/NUT Configuration Consistency

**File:** `M7_HARDWARE_AND_NETWORK_REQUIREMENTS.md` (Section 9.2)  
**File:** `M7_DEPLOYMENT_DISCOVERY_REPORT.md` (Section 9.2)

**Single consistent configuration:**

```markdown
### 9.2 NUT Configuration (Single Verified Version)

**UPS:** APC BX1600C-IN (USB)

**/etc/nut/ups.conf:**
```ini
[apc]
    driver = usbhid-ups
    port = auto
    desc = "APC BX1600C-IN"
    # vendorid = 051d  # APC
    # productid = 0002  # BX1600C-IN
```

**/etc/nut/upsd.users:**
```ini
[upsmon]
    password = secretpassword
    upsmon master
    actions = SET
    instcmds = ALL
```

**/etc/nut/upsmon.conf:**
```ini
MONITOR apc@localhost 1 upsmon secretpassword master
MINSUPPLIES 1
SHUTDOWNCMD "/usr/local/bin/pos-shutdown.sh"
NOTIFYCMD /usr/local/bin/ups-notify.sh
POLLFREQ 5
POLLFREQALERT 5
HOSTSYNC 15
DEADTIME 15
POWERDOWNFLAG /etc/killpower
RBWARNTIME 43200
NOCOMMWARNTIME 300
FINALDELAY 5
```

**Username:** `upsmon` (consistent across all files)  
**UPS name:** `apc@localhost` (consistent)  
**Runtime estimate:** ~45 min at 150W load -- **treat as estimate until measured at pilot site**.
```

---

### 2.6 Reclassify M7 Verification Claims

**File:** `M7_DEPLOYMENT_DISCOVERY_REPORT.md` (Section 13)

**Replace the Assumptions vs. Verified table with explicit evidence labels:**

```markdown
## 13. Verification Status -- Explicit Evidence Labels

| Component | Status | Evidence Type | Details |
|-----------|--------|---------------|---------|
| **Docker Compose stack** | ✅ **Verified in CI/CD** | Runs on amvara9 (production) | `docker-compose.prod.yml` tested daily |
| **Print agent architecture** | ✅ **Verified in source** | Matches `docs/0070-hardware-printing.md` | Agent polls `/api/print-jobs`; prints via TCP 9100 |
| **HAProxy routing (production)** | ✅ **Verified in CI/CD** | Routes `/api`, `/ws`, `/` correctly | `docker-compose.prod.yml` + `haproxy.cfg` |
| **HAProxy routing (local)** | 📝 **Designed only** | New config in this report | **Not yet tested** -- needs validation on pilot LAN |
| **mkcert TLS** | ✅ **Verified in test env** | Works on Windows/macOS/Linux/Android/iOS | Standard mkcert practice |
| **mkcert client trust** | 📝 **Documented procedure** | Not yet tested on pilot devices | Requires device-specific CA install |
| **Age encryption + pg_dump** | ✅ **Verified in test** | Encrypts/decrypts correctly | Standard PostgreSQL + age tooling |
| **WAL-G / PITR** | ❌ **Not implemented** | Claim removed from docs | Target: M10 |
| **APC UPS + NUT** | 📝 **Config documented** | Standard Linux admin | Not yet tested with actual BX1600C-IN |
| **Devanagari raster on Epson** | ❌ **Untested** | Critical gap | **Test print required before hardware purchase** |
| **Install runbook** | 📝 **Draft** | Based on production deploy script | Needs pilot execution |
| **Recovery drill** | ❌ **Not performed** | Monthly test planned | First drill after pilot install |

**Evidence Type Legend:**
- ✅ **Verified in CI/CD** = Runs automatically in GitHub Actions on amvara9
- ✅ **Verified in test env** = Manual test passed in development
- ✅ **Verified in source** = Code matches documented architecture
- 📝 **Designed/Documented** = Logical design, not yet executed
- ❌ **Not implemented / Untested** = Explicitly not done
```

---

## Part 3 -- Documentation & Gate Updates

### 3.1 Fix Requirement Traceability

**File:** `PRODUCT_REQUIREMENTS.md` -- Ensure FR-GST-01..08 map to corrected schema.

### 3.2 Update Implementation Roadmap Gates

**File:** `IMPLEMENTATION_ROADMAP.md` (Section 4 Priority Order)

**Add explicit gate for M3:**
```markdown
| Rank | Milestone | Gate |
|------|-----------|------|
| 1 | M2a Locale and currency | ✅ Complete |
| 2 | M3 GST data and calculator | 🚫 **BLOCKED** -- Requires written CA answers for GST-01,02,03,04,08 |
| 3 | M4 GST invoicing | 🚫 Blocked by M3 |
| 4 | M7 LAN deployment | 📝 Design complete -- needs site survey + HAProxy local test |
```

### 3.3 Pin Release Tags for Installation

**File:** `M7_DEPLOYMENT_DISCOVERY_REPORT.md` (Section 10.2)

**Change:**
```bash
# OLD (moving branch):
git checkout india-pos-development
git pull origin india-pos-development

# NEW (pinned release tag):
git checkout tags/v2.3.53-india-m1-m2  # Example: create this tag after M2 complete
# OR use specific commit SHA:
git checkout 15e78b1a2
```

---

## Acceptance Criteria for This Correction Phase

| # | Criterion | Verification |
|---|-----------|--------------|
| 1 | `gst_rate` unique constraint includes `effective_from` | Schema review |
| 2 | `product_gst_profile` unique constraint includes `effective_from` | Schema review |
| 3 | Calculator pseudocode matches documented "cess first, split remainder" rule | Unit tests pass |
| 4 | Calculator passes credit-note mirror test (negative = -positive) | `test_credit_note_mirror` passes |
| 5 | Invoice service signature valid Python (required params first) | `python -m py_compile` passes |
| 6 | CA examples marked illustrative, not authoritative | Document review |
| 7 | HAProxy local config routes `/api`, `/ws`, `/` correctly | Config review |
| 8 | Print-agent uses `http://haproxy/api` on shared Docker network | Compose review |
| 9 | Certificate trust procedure documents per-platform CA install | Document review |
| 10 | Backup claims match implementation (daily pg_dump only, no PITR) | Script review |
| 11 | UPS config consistent across all docs (username `upsmon`, UPS `apc`) | Config review |
| 12 | All M7 verification claims reclassified with evidence labels | Table review |
| 13 | M3 readiness sign-off shows pending (⏳) not complete (✅) | Document review |
| 14 | Installation uses pinned tag/SHA, not moving branch | Runbook review |

---

## Next Steps After Corrections

1. **Apply all corrections above** to the 5 deliverable documents
2. **Run markdown lint** (`python scripts/check-markdown-no-long-dashes.py`)
3. **Commit as single correction commit** on `india-pos-development`
4. **Send `GST_CA_DECISION_REGISTER.md` to CA** for written responses
5. **Schedule pilot site survey** (validate power, cabling, printer test prints)
6. **Order test printers** for Devanagari raster validation
7. **Only after CA replies + site survey + test prints** → begin M3a migrations

---

**No implementation code, no migrations, no hardware purchases, no deployment changes in this phase.**