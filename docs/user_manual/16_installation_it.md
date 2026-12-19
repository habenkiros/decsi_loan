# DECSI Loan Hub — Installation Manual for IT Staff

**Audience:** DECSI IT / infrastructure staff who install, run and update Loan Hub in the DECSI data centre.

End-user guides (admin / staff / customers) are in the [user manuals index](README.md).
This chapter covers **install, settings, daily operation, updates, backups and troubleshooting**.

All commands are run **on the server, inside the project folder** (for example `/opt/decsi_loan`).

---

## 1. What runs on the server

Loan Hub runs as five Docker containers, started together from `docker-compose.prod.yml`:

| Container | Role |
|-----------|------|
| **nginx** | HTTPS front door. The only container staff computers connect to |
| **web** | The application: staff hub (`/hub/`), Digital Apply (`/`), market portal |
| **db** | PostgreSQL 16 database. Private: not reachable from the network |
| **ops-tick** | Hourly health checks and scheduled jobs |
| **backup** | Nightly backup of the database and uploaded documents |

---

## 2. Requirements

### 2.1 Server

| Resource | Minimum | Recommended |
|----------|---------|-------------|
| CPU | 2 vCPU | 4 vCPU |
| RAM | 4 GB | 8 GB |
| Disk | 40 GB free | 100 GB+ (scanned documents and photos grow over time) |
| OS | Linux x86_64, e.g. Ubuntu 22.04 / 24.04 LTS | Same |
| Software | Docker Engine 24+ with Docker Compose v2, `openssl` | Same |

Install Docker on Ubuntu (needs internet):

```bash
curl -fsSL https://get.docker.com | sudo sh
```

Keep the server clock correct (NTP): staff two-factor codes depend on it.

### 2.2 Network

| From | To | Port | Why |
|------|----|------|-----|
| Staff computers | Loan Hub server | **443** (or the port chosen in §4) | Use the system |
| Loan Hub server | DECSI customer API | As DECSI provides | Customer lookup by customer number |
| Loan Hub server | Mail server | 587 | Password reset and alerts (optional) |

The database is never exposed to the network.

### 2.3 Staff computers

Current Chrome, Edge or Firefox; screen 1280×720 or larger. Field tablets that use GPS or the camera must use the HTTPS address.

---

## 3. Install

### 3.1 With internet on the server

```bash
cd /opt/decsi_loan
bash scripts/install_decsi.sh
```

### 3.2 Without internet (offline bundle from Seqela)

```bash
sha256sum -c decsi-loan-hub-<version>.tar.gz.sha256
sudo tar -xzf decsi-loan-hub-<version>.tar.gz -C /opt
cd /opt/decsi_loan
bash scripts/install_decsi.sh
```

The bundle contains all software (`images.tar`), so nothing is downloaded.

### 3.3 Questions the installer asks

Press **Enter** to skip any question you cannot answer yet; every answer can be changed later in `.env` (§5).

| Question | Answer |
|----------|--------|
| Hostname staff will use | Press Enter to use the server IP, or type a DNS name such as `loanhub.decsi.local` |
| DECSI customer API base URL | The `getCusByCusNo` service address from DECSI IT |
| Customer API key | Only if the customer API needs one |
| Email for error/health alerts | An IT mailbox |
| Create the first administrator? | Yes — choose a username, email and strong password |

The installer:

1. writes a secure `.env` with random secrets (it never overwrites an existing one);
2. installs the license key;
3. creates a temporary self-signed certificate;
4. starts the five containers and prepares the database;
5. creates the administrator and prints the go-live check.

### 3.4 Open the system

| Page | Address |
|------|---------|
| Staff login | `https://<server>/hub/login/` |
| Go-live status | `https://<server>/hub/ops/` |
| Digital Apply | `https://<server>/` |
| License status | `https://<server>/license/` |

The browser warns about the certificate until DECSI's own certificate is installed (§6.1). On first login, each staff member sets up two-factor authentication with an authenticator app.

---

## 4. If ports 80 / 443 are already used

If another program (for example Apache) already uses port 80 or 443, nginx does not start and shows `address already in use`.

Find the program:

```bash
sudo ss -ltnp | grep -E ':(80|443) '
```

If that program is not needed, stop it (`sudo systemctl disable --now apache2`). If it is needed, give Loan Hub other ports. Check which are free:

```bash
for p in 8088 8443 9080 9443; do sudo ss -ltn "sport = :$p" | grep -q LISTEN && echo "$p used" || echo "$p free"; done
```

Then set them in `.env` (example: 8088 and 8443) and include the HTTPS port in the two addresses:

```
HTTP_PORT=8088
HTTPS_PORT=8443
SITE_URL=https://10.10.16.155:8443
CSRF_TRUSTED_ORIGINS=https://10.10.16.155:8443
```

Apply and test:

```bash
docker compose -f docker-compose.prod.yml up -d
curl -sk https://localhost:8443/healthz/
```

Staff then use the full address with the port, e.g. `https://10.10.16.155:8443/hub/login/`. If the server firewall is on, open the port: `sudo ufw allow 8443/tcp`.

---

## 5. Settings (`.env`)

All settings are in the `.env` file in the project folder. Edit it, then apply:

```bash
nano .env
docker compose -f docker-compose.prod.yml up -d
```

| Setting | Meaning |
|---------|---------|
| `ALLOWED_HOSTS` | Server names / IPs staff may use, comma-separated |
| `SITE_URL`, `CSRF_TRUSTED_ORIGINS` | The full `https://` address staff use (add `:port` if not 443). Change together with `ALLOWED_HOSTS`, or sign-in fails |
| `DECSI_BASE_URL`, `DECSI_CBS_API_KEY` | DECSI customer API (customer lookup) |
| `DECSI_CBS_LEDGER_MODE=manual` | No Temenos booking API yet: officers record the Temenos loan account at disbursement. Keep `manual` until DECSI provides the API |
| `ADMIN_EMAIL`, `ADMINS` | Who receives error and health alerts |
| `EMAIL_*` | Mail server, for password reset and alerts |
| `BACKUP_OFFSITE_DIR` | Second disk / NAS for a copy of every backup (strongly recommended) |
| `LICENSE_KEY` | Seqela license (also in `deploy/license/license.key`) |

`.env` holds passwords. Keep it secret and keep an offline copy together with the license key. Leave `DEBUG=False` and leave `OPENAI_API_KEY` empty.

---

## 6. After install

### 6.1 Install DECSI's certificate

Replace the temporary certificate with DECSI's, using the same file names, then restart nginx:

```bash
cp decsi.crt deploy/nginx/certs/server.crt
cp decsi.key deploy/nginx/certs/server.key
docker compose -f docker-compose.prod.yml restart nginx
```

### 6.2 Check readiness

```bash
docker compose -f docker-compose.prod.yml exec web python manage.py go_live_check
docker compose -f docker-compose.prod.yml exec web python manage.py cbs_cutover_check --target manual --customer <real customer no.>
```

The same status is shown at `/hub/ops/`. Items not yet connected (Ado Pay, SMTP, SMS) are listed as warnings; they do not stop the system from working.

### 6.3 More administrators

```bash
docker compose -f docker-compose.prod.yml exec web python manage.py createsuperuser
```

Other staff accounts, roles and branches are created in the hub by an administrator (see the Admin manual).

---

## 7. Daily operation

| Task | Command |
|------|---------|
| Status of all containers | `docker compose -f docker-compose.prod.yml ps` |
| Quick health test | `curl -sk https://localhost/healthz/` (add `:port` if changed) |
| Application log | `docker compose -f docker-compose.prod.yml logs --tail 200 web` |
| Restart everything | `docker compose -f docker-compose.prod.yml restart` |
| Stop / start | `docker compose -f docker-compose.prod.yml down` / `up -d` |
| License status | `docker compose -f docker-compose.prod.yml exec web python manage.py check_license` |

Containers start again automatically after a server reboot.

> **Never** run `docker compose … down -v`: the `-v` deletes the database and all uploaded documents.

---

## 8. Backups

A backup of the database and uploaded documents runs every night at 00:00 (Addis Ababa time). Files are in `backups/` (named `decsi_backup_YYYYMMDD_HHMMSS.tar.gz`, with a `.sha256` checksum) and kept 14 days. With `BACKUP_OFFSITE_DIR` set, each backup is also copied there.

Take a backup now:

```bash
docker compose -f docker-compose.prod.yml run --rm backup /scripts/run_backup.sh
```

Restore a backup (stops the system while restoring):

```bash
COMPOSE_FILE=docker-compose.prod.yml deploy/backup/restore_backup.sh backups/decsi_backup_<date>.tar.gz
```

Test a restore at least once a quarter on a spare machine, not on the live server.

---

## 9. Updating to a new version

Always back up first.

With internet (git):

```bash
docker compose -f docker-compose.prod.yml run --rm backup /scripts/run_backup.sh
git pull
APP_VERSION=$(git rev-parse --short HEAD) docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml ps
```

Offline: unpack the new bundle over the project folder (your `.env`, certificates and backups are kept), then run `bash scripts/install_decsi.sh` again.

Database changes are applied automatically when the web container starts.

---

## 10. Troubleshooting

| Problem | What to do |
|---------|------------|
| `failed to resolve reference "docker.io/…"` / `network is unreachable` | The server cannot download software. Use the offline bundle (§3.2) |
| nginx: `address already in use` | Another program uses the port. See §4 |
| Page does not open from staff PCs, but `curl` on the server works | Open the port in the server firewall and any network firewall between |
| `Bad Request (400)` | The address staff typed is not in `ALLOWED_HOSTS`. Add it (§5) |
| Sign-in fails with `CSRF verification failed` | `CSRF_TRUSTED_ORIGINS` does not match the address, including the port (§5) |
| Customer lookup fails | Check `DECSI_BASE_URL`; test with `cbs_cutover_check` (§6.2) |
| License page shows expired / invalid | Contact Seqela with the server hostname and the `/license/` status |
| Two-factor codes rejected for everyone | Server clock is wrong — fix NTP |
| `.env already exists — leaving it unchanged` but `.env` is empty | Delete the empty file (`rm .env`) and run the installer again |

Support: Seqela — quote the server hostname, the `/license/` status and the output of `docker compose -f docker-compose.prod.yml ps`.
