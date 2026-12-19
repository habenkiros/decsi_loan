# Rebuilding the manual screenshots

`make_screenshots.py` walks a loan through the system as each role on a **throw-away test site** and saves every screenshot the chapters use into `docs/user_manual/screenshots/`. Never run it against a live site: it creates loans, groups and applications.

Needs Docker, Node 22+ and Google Chrome.

```bash
# 1. Throw-away database and site (ci.env: DEBUG=True, DB on 127.0.0.1:55432, LICENSE_ENFORCE=False)
docker run -d --rm --name manual-pg -e POSTGRES_DB=decsiloandb -e POSTGRES_USER=decsiloandbuser \
  -e POSTGRES_PASSWORD=manual-only -p 55432:5432 postgres:16
docker run --rm --network host --env-file ci.env -v "$PWD":/app -w /app decsi_loan-web:latest \
  sh -c "python manage.py migrate --noinput && python manage.py seed_sample_data"

# 2. A superuser for the admin screens, with the seed password
export SEED_PW=$(python3 -c "import re;print(re.search(r\"DEFAULT_PASSWORD\s*=\s*'([^']+)'\",open('loans/management/commands/seed_sample_data.py').read()).group(1))")
docker run --rm --network host --env-file ci.env -e PW="$SEED_PW" -v "$PWD":/app -w /app decsi_loan-web:latest python manage.py shell -c "
import os; from loans.models import CustomUser as U
u,_=U.objects.get_or_create(username='manual.admin', defaults={'email':'manual.admin@decsi.local'})
u.is_superuser=u.is_staff=True; u.role='superadmin'; u.first_name='Manual'; u.last_name='Admin'; u.set_password(os.environ['PW']); u.save()"

# 3. Run the site like DECSI production (manual core-banking mode), without two-step sign-in
docker run -d --rm --name manual-site --network host --env-file ci.env -e MFA_REQUIRED=False \
  -e DECSI_CBS_LEDGER_MODE=manual -v "$PWD":/app -w /app decsi_loan-web:latest python manage.py runserver 127.0.0.1:8765

# 4. Take the screenshots (about 5 minutes), then rebuild the PDF
python3 docs/user_manual/tools/make_screenshots.py
docker run --rm -u "$(id -u):$(id -g)" -v "$PWD":/app -w /app decsi_loan-web:latest python docs/user_manual/build_pdf.py

docker stop manual-site manual-pg
```

Start from a fresh database each time: the script expects the seeded sample loans.

`capture.js` is the browser engine; `fill.js` holds the form helpers it injects into each page.
