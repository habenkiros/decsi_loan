# Running DECSI Loan Hub in production

`docker-compose.yml` is for development: it mounts the working folder into the
container and runs Django's development server. **Do not use it for the pilot or
live system.** Use `docker-compose.prod.yml`, described here.

## What the production stack runs

| Service | What it does |
|---------|--------------|
| `nginx` | HTTPS on port 443; port 80 only redirects to HTTPS |
| `web` | The app (gunicorn, non-root), built into the image — no live code folder |
| `db` | PostgreSQL 16, not reachable from outside the server |
| `ops-tick` | Every hour: SLA alerts, then `check_ops_health --alert` |
| `backup` | Every night at 00:00 Addis Ababa time: database + uploads, checked, optional second copy |

Container logs are capped at 5 × 20 MB per service, so they cannot fill the disk.

## First install

The quickest path is `./scripts/install_decsi.sh`. It does steps 1–5 below, makes a temporary certificate, and prints the go-live checks (see `INSTALL_DECSI.md`). The manual steps follow.

Core banking: DECSI has only the customer API today, so set `DECSI_CBS_LEDGER_MODE=manual` with `DECSI_BASE_URL` pointing at it and `DECSI_CUSTOMER_FALLBACK_MOCK=False`. Officers then record the Temenos loan account at disbursement. See `docs/deployment/CBS_CUTOVER_CHECKLIST.md`.

1. Copy `.env.example` to `.env` and set at least:
   - `DEBUG=False`
   - `SECRET_KEY` — a new random value (the app refuses to start with a weak one)
   - `DB_PASSWORD` — a strong password (the demo default is refused)
   - `ALLOWED_HOSTS` — the server's hostname(s) or IP(s), never `*`
   - `SITE_URL` and `CSRF_TRUSTED_ORIGINS` — e.g. `https://loanhub.decsi.local`
   - `HTTPS_SECURE_COOKIES=1` once the certificate is trusted by staff browsers
   - `ADMINS` — who gets error and health alerts, e.g. `it-ops@decsi.com.et`
   - `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend` and the `EMAIL_*` values
   - `LICENSE_KEY` or `LICENSE_KEY_FILE` from Seqela
2. Put the TLS certificate in `deploy/nginx/certs/server.crt` (full chain) and the
   key in `deploy/nginx/certs/server.key`, or set `TLS_CERT_DIR` to their folder.
3. Choose where backups go:
   - `BACKUP_HOST_DIR` — main backup folder (default `./backups`)
   - `BACKUP_OFFSITE_DIR` — a **second disk, NAS or network share**; strongly recommended
4. Start it:

   ```bash
   APP_VERSION=$(git rev-parse --short HEAD) docker compose -f docker-compose.prod.yml up -d --build
   docker compose -f docker-compose.prod.yml ps
   ```

   Database migrations and static files run automatically when `web` starts.
5. Create the first administrator:

   ```bash
   docker compose -f docker-compose.prod.yml exec web python manage.py createsuperuser
   ```

6. Sign in and open **Go-live status** (`/hub/ops/`) to see which integrations
   are still in test mode.

## Updating to a new version

```bash
git pull
docker compose -f docker-compose.prod.yml run --rm backup /scripts/run_backup.sh   # backup first
APP_VERSION=$(git rev-parse --short HEAD) docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml ps        # web should become "healthy"
```

Each build is tagged with the git commit (`decsi-loan-hub:<commit>`). To roll back,
start the previous tag and, if the update changed the database, restore the backup
taken just before it:

```bash
APP_VERSION=<previous commit> docker compose -f docker-compose.prod.yml up -d --no-build web ops-tick
```

## Backups

- Nightly archive: `decsi_backup_YYYYMMDD_HHMMSS.tar.gz` plus a `.sha256` checksum.
- Each run checks that the database dump can be read back and the archive opens
  before keeping it. A failed run leaves no half-written archive behind.
- With `BACKUP_OFFSITE_DIR` set, the archive is copied there and the copy's
  checksum is verified.
- Kept for `BACKUP_RETENTION_DAYS` (default 14) in both places.

Manual backup:

```bash
docker compose -f docker-compose.prod.yml run --rm backup /scripts/run_backup.sh
```

### Restoring

```bash
COMPOSE_FILE=docker-compose.prod.yml deploy/backup/restore_backup.sh backups/decsi_backup_….tar.gz
```

The script checks the checksum, asks you to type `RESTORE`, stops the app,
replaces the database and uploaded files, and starts the app again.

**Test a restore at least once a quarter** on a spare machine, not on the live server.

## Monitoring and alerts

- `https://<server>/healthz/` returns `{"ok": true}` (HTTP 200) when the app can
  reach the database, and HTTP 503 when it cannot. Point any uptime monitor at it.
- Every server error (HTTP 500) is emailed to `ADMINS` with the details.
- Every hour `check_ops_health` checks:
  - the database answers
  - the newest backup is less than `OPS_BACKUP_MAX_AGE_HOURS` (default 26) old
  - the uploads and backup disks have at least `OPS_MIN_FREE_DISK_PERCENT` (default 10%) free
  - the license is valid and not within 14 days of expiring

  Problems are emailed to `ADMINS`, at most every 12 hours while they last
  (`OPS_ALERT_REPEAT_HOURS`), and at once when something new goes wrong.

Run the checks by hand:

```bash
docker compose -f docker-compose.prod.yml exec web python manage.py check_ops_health
```

Logs:

```bash
docker compose -f docker-compose.prod.yml logs --tail 200 web
docker compose -f docker-compose.prod.yml logs --tail 200 backup
```
