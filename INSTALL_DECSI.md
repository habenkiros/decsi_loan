# DECSI / Dedebit — quick install (production)

You need a Linux server with **Docker Engine 24+** and **Docker Compose v2**, plus `openssl`.
Minimum: 2 vCPU · 4 GB RAM · 40 GB disk (recommended 4 vCPU · 8 GB · 100 GB).

---

## Install

From the unpacked release bundle (offline: images included), or a git clone:

```bash
cd /opt/decsi_loan
SITE_HOST=loanhub.decsi.local \
DECSI_BASE_URL=https://<customer-api-host> \
ADMIN_EMAIL=it-ops@<decsi-domain> \
./scripts/install_decsi.sh
```

The script:

1. Creates a secure `.env` (never overwrites an existing one):
   - `DEBUG=False`, MFA on, HTTPS cookies;
   - customer API live;
   - core banking in **manual mode**: no Temenos booking API, so officers record the Temenos loan account.
2. Installs the license key from `deploy/license/license.key` or `LICENSE_KEY`.
3. Makes a temporary self-signed certificate if none is in `deploy/nginx/certs/`.
4. Starts the production stack `docker-compose.prod.yml`: nginx HTTPS, gunicorn, private Postgres, hourly health checks, nightly backups. Migrations run automatically.
5. Offers to create the first administrator, then prints the go-live checks.

Then open:

| Page | URL |
|------|-----|
| Staff login | `https://<host>/hub/login/` |
| Go-live status | `https://<host>/hub/ops/` |
| Digital Apply | `https://<host>/` |
| License | `https://<host>/license/` |

---

## After install

1. **Replace the temporary certificate** (browsers show "Not secure" until you do):
   - Make a key and certificate request on the server (the key never leaves it):
     `sudo ./scripts/server_cert.sh request loanhub.decsi.com.et`
   - Send `deploy/nginx/certs/pending/server.csr` to DECSI IT. Ask for a DNS record
     `loanhub.decsi.com.et` → this server's IP, and a server certificate plus the CA chain (PEM / Base-64).
   - Install what comes back:
     `sudo ./scripts/server_cert.sh install loanhub.crt ca-chain.crt`
     It checks the certificate matches the key and the name, backs up the old one, adds the name to
     `ALLOWED_HOSTS`, `SITE_URL` and `CSRF_TRUSTED_ORIGINS` in `.env`, and restarts nginx and web.
   - `./scripts/server_cert.sh status` shows what is being served.
   - Staff then open `https://loanhub.decsi.com.et:<HTTPS_PORT>/hub/login/` by name, not by IP.
     With DECSI's internal CA, PCs must trust that CA (domain PCs normally do through Group Policy);
     tablets need the CA installed once.
2. Fill SMTP (`EMAIL_*`), `ADMINS` and `BACKUP_OFFSITE_DIR` in `.env`, then:
   `docker compose -f docker-compose.prod.yml up -d`
3. Check:

```bash
docker compose -f docker-compose.prod.yml exec web python manage.py go_live_check
docker compose -f docker-compose.prod.yml exec web python manage.py cbs_cutover_check --customer <real customer no.>
```

Keep an offline copy of `.env` and `deploy/license/license.key`.

---

## Non-interactive (automation)

```bash
NONINTERACTIVE=1 CREATE_SUPERUSER=0 SITE_HOST=… DECSI_BASE_URL=… ./scripts/install_decsi.sh
docker compose -f docker-compose.prod.yml exec web python manage.py createsuperuser
```

---

## For Seqela: build the offline bundle

On a machine with internet (the bundle is built from the last commit):

```bash
./scripts/build_release_bundle.sh     # → release/decsi-loan-hub-<version>.tar.gz + .sha256
```

---

## More detail

- Full on-prem guide: [`docs/deployment/DEDEBIT_ON_PREM_INSTALLATION.md`](docs/deployment/DEDEBIT_ON_PREM_INSTALLATION.md)
- Production operations (updates, backups, alerts): [`deploy/PRODUCTION.md`](deploy/PRODUCTION.md)
- Core banking cutover: [`docs/deployment/CBS_CUTOVER_CHECKLIST.md`](docs/deployment/CBS_CUTOVER_CHECKLIST.md)

## Support

License / install issues → Seqela · quote the server hostname and the `/license/` status.
