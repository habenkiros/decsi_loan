# Dedebit (DECSI) — On-Premises Installation Guide

**Audience:** Dedebit Credit and Savings Institution (DECSI) technical / infrastructure team  
**Product:** AI-powered Credit Intelligence (Loan Hub + Digital Apply + collateral + market)  
**Vendor:** Seqela Technologies  
**Deploy model:** On-premises (your data centre / private cloud)  
**Licensing:** Signed **license key** with an **expiry date** (renewed by Seqela)  
**GitHub:** https://github.com/habenkiros/decsi_loan  

This pack is what IT needs to install, license, smoke-test, and hand over to operations. Prepare the items in [`DECSI_INFRASTRUCTURE_REQUIREMENTS.md`](DECSI_INFRASTRUCTURE_REQUIREMENTS.md) before installation day.

Related end-user manuals (admin / staff / customers) live under `docs/user_manual/` and inside the app at `/hub/help/`.

---

## Quick start

On a Linux server with Docker 24+ and Compose v2, from the unpacked release (or a git clone):

```bash
cd /opt/decsi_loan
SITE_HOST=loanhub.decsi.local DECSI_BASE_URL=https://<customer-api-host> ./scripts/install_decsi.sh
```

The script creates a production `.env`, installs the license, and starts the HTTPS production stack (`docker-compose.prod.yml`). It then checks the license and prints the go-live checks. Section 4 explains each step.

Short handout: [`INSTALL_DECSI.md`](../../INSTALL_DECSI.md) at the repo root.

Related: [`MULTI_SERVER_HA.md`](MULTI_SERVER_HA.md) (shared Postgres + shared media), [`CBS_CUTOVER_CHECKLIST.md`](CBS_CUTOVER_CHECKLIST.md), [`SECRET_ROTATION_PLAN.md`](SECRET_ROTATION_PLAN.md).

---

## 1. What you receive from Seqela

| Item | Purpose |
|------|---------|
| Release bundle `decsi-loan-hub-<version>.tar.gz` + `.sha256` | The software and all Docker images (installs without internet) |
| This installation guide | Step-by-step bring-up |
| **`LICENSE_KEY`** (string starting with `SEQLA1.`) | Activates the product until the embedded expiry date |
| Optional: user manuals PDF | Training / ops |

**Current key (this pack):** the **Year‑1** production key in `deploy/license/license.key` (valid until **2027-09-13**). Seqela issues renewals.

You do **not** receive Seqela’s private signing key. Only Seqela can issue or extend license keys.

---

## 2. Minimum server requirements

| Resource | Minimum (pilot) | Recommended |
|----------|-----------------|-------------|
| CPU | 2 vCPU | 4 vCPU |
| RAM | 4 GB | 8 GB |
| Disk | 40 GB SSD free | 100 GB+ (document media grows) |
| OS | Ubuntu 22.04 LTS or RHEL 8/9 (x86_64) | Same |
| Software | Docker Engine **24+**, Docker Compose **v2**, `openssl` (Git only for a git install) | Same |
| Network | LAN to staff PCs; static IP or DNS name; route to the DECSI customer API | NTP synchronized (required for MFA) |

**Ports**

| Port | Use |
|------|-----|
| 443/tcp | HTTPS — staff hub and Digital Apply (nginx) |
| 80/tcp | Redirects to HTTPS only |
| Outbound to DECSI customer API | From the server to the Temenos customer API host |
| 5432/tcp | PostgreSQL — inside Docker only, **not** opened on the host |

---

## 3. License key model (important)

### 3.1 How it works

1. Seqela issues a signed key for **Dedebit / DECSI** with:
   - Organization name and code  
   - **Issue date** and **expiry date**  
   - Feature flags (hub, Digital Apply, market, collateral, …)
2. Dedebit IT places the key in `.env` as `LICENSE_KEY=...` (or in `deploy/license/license.key`).
3. The app verifies the signature **offline** (no phone-home) using Seqela’s public key baked into the product.
4. While the key is valid, the product runs normally.
5. Hub shows a **warning banner** when ≤ 30 days remain.
6. After expiry, a short **grace period** (default **7 days**) still allows login so IT can install a renewal key.
7. After grace, the product **locks** until a new key is installed (status page `/license/` stays reachable).

### 3.2 Install the license

```bash
# Option A — .env
echo 'LICENSE_KEY=SEQLA1.xxxxx.yyyyy' >> /opt/decsi_loan/.env

# Option B — file (one line, no quotes)
mkdir -p /opt/decsi_loan/deploy/license
nano /opt/decsi_loan/deploy/license/license.key
```

Recommended production settings:

```bash
LICENSE_ENFORCE=True
LICENSE_GRACE_DAYS=7
```

Check status:

```bash
docker compose -f docker-compose.prod.yml exec web python manage.py check_license
# or open https://<host>/license/
```

### 3.3 Renew before expiry

1. Contact Seqela with your `org_code` (e.g. `DECSI`) and desired new expiry date.  
2. Receive a new `SEQLA1.…` string.  
3. Replace `LICENSE_KEY` (or `license.key`).  
4. `docker compose -f docker-compose.prod.yml restart web ops-tick`  
5. Confirm `/license/` shows **Valid** and the new expiry.

**Do not** edit the middle of the key — any change invalidates the signature.

---

## 4. Installation steps (production stack)

The production stack is `docker-compose.prod.yml`: nginx (HTTPS), the app under gunicorn as a non-root user, Postgres with no port open on the host, an hourly health job, and nightly backups. `docker-compose.yml` is for Seqela development only. Do not use it at DECSI.

### Step 1 — Prepare the host

```bash
sudo apt update
sudo apt install -y ca-certificates curl openssl
# Install Docker Engine 24+ and Compose v2 per Docker docs for your OS
docker --version
docker compose version
timedatectl status   # NTP must be active (MFA codes depend on the clock)
```

Firewall: open **443** (and 80, which only redirects to 443) to staff networks. Nothing else needs to be reachable from outside the server.

### Step 2 — Get the release

**Data centre without internet (recommended):** Seqela delivers `decsi-loan-hub-<version>.tar.gz` plus a `.sha256` file. The bundle holds all Docker images, so nothing is downloaded during install.

```bash
sha256sum -c decsi-loan-hub-<version>.tar.gz.sha256
sudo mkdir -p /opt && sudo tar -xzf decsi-loan-hub-<version>.tar.gz -C /opt
cd /opt/decsi_loan
```

**With internet:** `git clone https://github.com/habenkiros/decsi_loan.git /opt/decsi_loan` (the images are then built on the server).

### Step 3 — Run the installer

```bash
cd /opt/decsi_loan
SITE_HOST=loanhub.decsi.local \
DECSI_BASE_URL=https://<customer-api-host> \
ADMIN_EMAIL=it-ops@<decsi-domain> \
./scripts/install_decsi.sh
```

The installer:

1. Writes `.env` (mode 600) with a new `SECRET_KEY` and database password:
   - `DEBUG=False`, MFA on, secure HTTPS cookies;
   - the customer API live, with no demo fallback;
   - core banking in manual mode (see section 5).
2. Installs the license key from `deploy/license/license.key` or `LICENSE_KEY`.
3. Creates a **temporary self-signed certificate** if `deploy/nginx/certs/server.crt` is missing.
4. Loads `images.tar` (offline bundle) or builds the images, then starts the stack. Migrations run automatically.
5. Waits until the app is healthy, checks the license, offers to create the first administrator, and prints the go-live checks.

An existing `.env` is never overwritten; the installer only warns about unsafe values in it.

### Step 4 — Install DECSI's certificate

Put the certificate issued by DECSI's CA (full chain) and its key in `deploy/nginx/certs/server.crt` and `deploy/nginx/certs/server.key`, then:

```bash
docker compose -f docker-compose.prod.yml restart nginx
```

### Step 5 — Settings to finish in `.env`

| Setting | What to put |
|---|---|
| `EMAIL_BACKEND` + `EMAIL_*` | DECSI SMTP relay, so password resets and alerts are delivered |
| `ADMINS` | Who receives error and health alerts |
| `BACKUP_OFFSITE_DIR` | A second disk or NAS for a copy of every backup |
| `DECSI_CBS_API_KEY` | Only if DECSI's customer API requires a key |
| `ADOPAY_*`, `FAYDA_*`, `APPLICANT_SMS_*`, `SANCTIONS_*` | When each service is connected; until then they stay in test mode and `/hub/ops/` says so |
| `OPENAI_API_KEY` | **Leave empty.** A key sends applicant text to an outside service. The assistant works in offline mode without it. |

After any change: `docker compose -f docker-compose.prod.yml up -d`.

### Step 6 — Check and open

```bash
docker compose -f docker-compose.prod.yml ps                      # all services Up, web healthy
docker compose -f docker-compose.prod.yml exec web python manage.py go_live_check
docker compose -f docker-compose.prod.yml exec web python manage.py cbs_cutover_check --customer <real customer no.>
```

| Surface | URL |
|---------|-----|
| Staff hub | `https://<host>/hub/login/` |
| Go-live status | `https://<host>/hub/ops/` |
| Digital Apply | `https://<host>/` |
| License status | `https://<host>/license/` |
| In-app Help | `https://<host>/hub/help/` |

### Step 7 — Post-install configuration (functional go-live)

As administrator in the hub **Settings** (see the Admin user manual):

1. Districts → Branches → geography
2. Staff users + roles + branch/district
3. Loan categories + document packs
4. Approval committees
5. Collateral / estimation mode
6. Digital Apply open/fee/security
7. MFA enrollment for every staff account

Optional Excel imports. The blank templates are in `docs/migration_templates/` and can also be downloaded in the hub. Put the filled files in `/opt/decsi_loan/import/`, then:

```bash
docker compose -f docker-compose.prod.yml run --rm -v "$PWD/import:/import:ro" web \
  python manage.py import_migration_pack /import/DECSI_Migration_Pack.xlsx --dry-run --default-password "<one-time password>"
# no errors? run it again without --dry-run
```

Imported users must change the one-time password at first login.

---

## 5. Core banking (Temenos) — what is connected

| Function | Status at DECSI | How the Hub behaves |
|---|---|---|
| Customer details (`getCusByCusNo … /custdets`) | **API available — live** | Sheet 1 and Digital Apply look customers up in Temenos. If the API is down or the number is unknown, the Hub says so. It never shows demo customers in production. |
| Disbursement booking | **No API** | Disbursement goes **only to the client's core-banking account**, after **Finance approval**. The CBS team books the loan in Temenos. The officer then confirms disbursement in the Hub and must type the **Temenos loan account** (and the transaction reference, if any). The same account cannot be recorded on two loans. |
| Outstanding balance | No API | Not called. Portfolio figures come from Hub data. |
| Account transactions | No API | Not called. Banking behaviour uses uploaded bank statements. |

This is `DECSI_CBS_LEDGER_MODE=manual`. The booking, outstanding and transaction integrations are already built. When DECSI delivers those APIs, set `DECSI_CBS_LEDGER_MODE=live` and follow [`CBS_CUTOVER_CHECKLIST.md`](CBS_CUTOVER_CHECKLIST.md).

---

## 6. Smoke test checklist (IT acceptance)

| # | Test | Expected |
|---|------|----------|
| 1 | `docker compose -f docker-compose.prod.yml ps` | `web` healthy, `db` healthy, `nginx`, `ops-tick`, `backup` Up |
| 2 | `http://<host>/` | Redirects to `https://<host>/` |
| 3 | `/license/` | Valid · correct org · future expiry |
| 4 | Administrator login | Asked to set up MFA, then hub home |
| 5 | `go_live_check` | 0 blockers |
| 6 | `cbs_cutover_check --customer <no.>` | Customer lookup PASS, `provider=decsi_party` |
| 7 | Create staff loan, look up a real customer number | Name and phone filled from Temenos |
| 8 | Upload a document | Opens only for signed-in staff |
| 9 | Disburse a test loan after Finance approval | Asks for the Temenos loan account |
| 10 | `docker compose -f docker-compose.prod.yml restart` | Data persists |
| 11 | Backup run (below) | Archive in `backups/`, readable by root only |

---

## 7. Backup, restore and update

**Automatic:** the `backup` service runs every night at **00:00 Africa/Addis_Ababa**. Each archive holds the database and uploaded files, with a checksum. Archives are kept 14 days (`BACKUP_RETENTION_DAYS`) and copied to `BACKUP_OFFSITE_DIR` when set. The go-live page and the hourly health job warn when the newest backup is older than 26 hours.

```bash
docker compose -f docker-compose.prod.yml run --rm backup /scripts/run_backup.sh   # run one now
```

Also keep an offline copy of `.env` and `deploy/license/license.key`. Without the `.env` secrets, a backup cannot be restored into a working system. Restore steps: `deploy/backup/README.md`.

**Update to a new release**

```bash
cd /opt/decsi_loan
docker compose -f docker-compose.prod.yml run --rm backup /scripts/run_backup.sh   # backup first
# unpack the new bundle over this folder (keeps .env, certs, backups), then:
docker load -i images.tar
APP_VERSION=$(cat VERSION) docker compose -f docker-compose.prod.yml up -d --no-build
docker compose -f docker-compose.prod.yml exec web python manage.py go_live_check
```

Migrations run automatically when `web` starts. More detail: [`deploy/PRODUCTION.md`](../../deploy/PRODUCTION.md).

---

## 8. Troubleshooting

| Symptom | Action |
|---------|--------|
| Page says “Product license inactive” | Check `LICENSE_KEY`, expiry, then `check_license` |
| `DisallowedHost` / 400 | Add the host name to `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` (`https://…`) |
| Customer lookup fails | `cbs_cutover_check --customer <no.>`; check the route to the API host, `DECSI_BASE_URL`, `DECSI_CBS_API_KEY` |
| App refuses to start (`ImproperlyConfigured`) | `docker compose -f docker-compose.prod.yml logs web` — weak `SECRET_KEY`, `ALLOWED_HOSTS=*` or demo DB password |
| MFA codes fail | Fix server NTP / timezone |
| DB connection errors | Confirm the DB password, then `docker compose -f docker-compose.prod.yml logs db` |
| Need renewal | Email Seqela with org code + desired expiry |

---

## 9. Support contacts

| Role | Contact |
|------|---------|
| Seqela product / license renewal | Your Seqela account manager (request renewal key with desired expiry) |
| DECSI IT operations | Local Dedebit technical team |

---

## Document control

| Item | Value |
|------|--------|
| Customer | Dedebit Credit and Savings Institution (DECSI) |
| Product | AI-powered Credit Intelligence / Loan Hub |
| Install | Docker Compose on-premises (`docker-compose.prod.yml`) |
| License | `SEQLA1` Ed25519-signed key with expiry + grace |
| Companion | `docs/user_manual/06_installation_it.md`, user manuals PDF |
