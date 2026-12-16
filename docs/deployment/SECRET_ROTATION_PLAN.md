# Secret rotation plan — leaked `.env` values

Prepared 15 Dec 2026. Contains setting **names only**, never values.

## 1. What leaked

`.env` and `decsi_loan/.env` were committed between Jul 2024 and Sep 2026 (10 commits) and pushed to
GitHub `habenkiros/decsi_loan` (private) on `main` and `migration`. Untracking them on 14 Dec 2026 did
not remove them from history: anyone who had read access or a clone in that time has the values.

| Setting | Risk | Action |
|---|---|---|
| `SECRET_KEY` / `DJANGO_SECRET_KEY` | Forge sessions and signed data; decrypt MFA secrets from a DB dump | **Rotate** (§3) |
| `DB_PASSWORD` / `POSTGRES_PASSWORD` (`DB_USER`, `DB_NAME`) | Database login if the port is reachable | **Rotate** (§4) |
| `CHAPA_SECRET_KEY`, `CHAPA_PUBLIC_KEY` | Act on the Chapa merchant account | **Revoke at Chapa** (§5) — Chapa is no longer used |
| `LICENSE_KEY`, `deploy/license/license.key`, `docs/deployment/DEDEbit_LICENSE_KEY_7DAY.txt` | Signed licenses, valid until expiry; cannot be forged (private signing key was never committed) | Low; stop tracking, re-issue at renewal (§6) |
| Gebeta, Google Maps, Ado Pay, SMS keys | Not found in history | None |

## 2. Before you start

- [ ] List every place that runs with these values: local machines, demo/UAT server, any DECSI install.
      Each one needs §3–§4.
- [ ] Pick a quiet window: changing `SECRET_KEY` signs everyone out.
- [ ] Take a database backup.
- [ ] Generate new values on the server, never in chat or git:
  ```bash
  python -c "import secrets; print(secrets.token_urlsafe(50))"   # SECRET_KEY
  python -c "import secrets; print(secrets.token_urlsafe(32))"   # DB password
  ```
- [ ] Store the new values in a password manager, not in a file in the repo.

## 3. Rotate `SECRET_KEY` (per environment)

What depends on it here (Django 3.2, database sessions):

| Depends on `SECRET_KEY` | Effect of changing it |
|---|---|
| Login sessions | Everyone is signed out once — expected |
| Password-reset links, CSRF tokens, signed messages | Links/forms open at the time stop working — expected |
| **MFA secrets** (`CustomUser.mfa_secret_encrypted`, key = SHA-256 of `SECRET_KEY`, `loans/security.py`) | **Breaks MFA for every enrolled user.** Decryption with the new key fails, the code falls back to the raw ciphertext and every TOTP code is rejected |

Django 3.2 has no `SECRET_KEY_FALLBACKS` (added in 4.1), so MFA needs one of:

- **Option A — re-encrypt (recommended, no user impact).** `python manage.py reencrypt_mfa_secrets`
  decrypts each `mfa_secret_encrypted` with the old key and encrypts it with the new one. It reads the
  old key from the `OLD_SECRET_KEY` environment variable only, is a dry run unless `--apply`, is safe to
  re-run, also encrypts any legacy plaintext secrets, never prints secrets, and writes a
  `mfa_key_rotated` entry to the security audit log. Users it cannot read are listed by username.
- **Option B — re-enrol.** Clear `mfa_secret_encrypted` and `mfa_enabled` for all users; each sets up
  MFA again at next login. Only acceptable if few users have MFA.

Steps (Option A):
1. [ ] Stop the app (`docker compose stop web sla-tick`).
2. [ ] Set the new `SECRET_KEY` in `.env` (keep the old value at hand for step 3, not in `.env`).
3. [ ] Run the re-encrypt command — dry run first, check the counts, then apply:
   ```bash
   docker compose run --rm -e OLD_SECRET_KEY web python manage.py reencrypt_mfa_secrets
   docker compose run --rm -e OLD_SECRET_KEY web python manage.py reencrypt_mfa_secrets --apply
   ```
   (`-e OLD_SECRET_KEY` with no value passes it from your shell: `read -rs OLD_SECRET_KEY; export OLD_SECRET_KEY`.)
   "Unreadable" must be 0; otherwise the old key is wrong, or those users must set up MFA again.
4. [ ] `unset OLD_SECRET_KEY`. Remove `DJANGO_SECRET_KEY` from `.env` — settings only read `SECRET_KEY`.
5. [ ] Start the app; sign in as an MFA user and confirm a code is accepted.

## 4. Rotate the database password (per environment)

1. [ ] Change it in Postgres:
   `docker compose exec db psql -U <DB_USER> -d <DB_NAME> -c "ALTER USER <DB_USER> WITH PASSWORD '<new>';"`
2. [ ] Set the same value as `DB_PASSWORD` in `.env` (compose also passes it as `POSTGRES_PASSWORD`;
       that one only matters when the volume is first created).
3. [ ] `docker compose up -d web sla-tick` and check the app loads.
4. [ ] Confirm the DB port is not published outside the host (`docker compose ps`; no `0.0.0.0:5432`).

Can be done in the same window as §3.

## 5. Chapa

Chapa was replaced by Ado Pay (Dec 2026), so nothing in the app needs these keys.
- [ ] In the Chapa merchant dashboard: revoke/regenerate the secret and public keys.
- [ ] If the account is no longer needed, close it.
- [ ] Remove any `CHAPA_*` lines left in server `.env` files.

## 6. License files

- [ ] Stop tracking `deploy/license/license.key` and `docs/deployment/DEDEbit_LICENSE_KEY_7DAY.txt`
      (`git rm --cached`, add to `.gitignore`); deliver licenses outside git.
- [ ] Keep `deploy/license/private_key.pem` out of git (already ignored) and off customer servers.
- [ ] At next renewal, issue a new license; old ones expire on their own date.

## 7. Clean the git history (optional, after §3–§5)

Rotation is what protects you; rewriting history only stops the old values being read later.
Because the repo is private, this can wait. If done:
- [ ] Use `git filter-repo --path .env --path decsi_loan/.env --invert-paths` on a fresh mirror clone.
- [ ] Force-push all branches and tags; everyone re-clones; old forks/clones still hold the values.
- [ ] Ask GitHub support to purge cached views if the repo was ever public.

## 8. Afterwards

- [ ] Check GitHub's collaborator list and deploy keys; remove anyone who no longer needs access.
- [ ] Turn on GitHub secret scanning / push protection for the repo.
- [ ] Note the rotation date here.
