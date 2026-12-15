# Deployment (Vercel + Neon)

Code and config preparation only. This repo does **not** create Vercel or Neon
resources. Two Vercel projects are required; do not deploy the repository
root as a single app.

| Project | Root Directory | Framework detection |
|---------|----------------|---------------------|
| Backend API | `backend` | Django via `manage.py` + `WSGI_APPLICATION` → `config.wsgi.application` |
| Frontend | `frontend` | Next.js |

Python is pinned in `backend/.python-version` (**3.13**). Vercel runs
`collectstatic` automatically because `STATIC_ROOT` is set. Function timeout
is 60s (`backend/vercel.json`).

---

## What you must do by hand

1. Create a Neon project (or attach the Vercel Neon integration).
2. Create two Vercel projects pointing at this Git repo with the root
   directories above.
3. Fill in every **you provide** variable in the tables below.
4. Run `manage.py migrate` against Neon's **direct** (non-pooler) URL.
5. Deploy backend, then frontend (frontend needs the live API origin).
6. Put the live frontend origin into backend `CORS_ALLOWED_ORIGINS`.
7. Create a Cloudinary account and set media credentials on the backend
   project before relying on evidence uploads in production.

`settings/dev.py` is unchanged. Local `manage.py` still uses it unless
`VERCEL=1` or `DJANGO_SETTINGS_MODULE` is set.

---

## Local vs Production databases

These are **intentionally separate**. Do not treat a string from the Neon
console as production, and do not put a Neon URL in local `backend/.env`.

| Environment | Database | How you get the URL |
|-------------|----------|---------------------|
| Local dev | User-space Postgres via `backend/scripts/start_db.ps1` (port **5433**, `audit_tracker`) | `backend/.env` as in `.env.example` (`postgres://postgres@localhost:5433/audit_tracker`). No Neon project. |
| Production | Vercel-managed Neon (endpoint `ep-shiny-mud-b1qv6cwb`, host contains `-pooler` only on the **pooled** URL) | Exact values on the **recommendation-backend** Vercel project. Pooled `DATABASE_URL` for the running app; `DATABASE_URL_UNPOOLED` / `POSTGRES_URL_NON_POOLING` for `migrate` / `createsuperuser`. |

Copying connection strings by hand from the Neon console is **discouraged**.
The console can show a different Neon project or branch than the one the
Vercel Neon integration attached (this already happened: console project
`curly-wave-26296691` / `ep-aged-pine-b1p9bn0z` is not production). For
anything that must touch production, pull the current value from Vercel
(`vercel env pull --environment=production` into a **temp** file, or copy
from the Vercel dashboard env UI), use it for that one command, and do not
commit it.

---

## Neon Postgres

`dj-database-url` + `psycopg` already read `DATABASE_URL`. The same code path
works for local Postgres and Neon. Only the URL (and SSL) change.

Neon issues **two** connection strings per branch. They are not interchangeable:

| Use | Which string | How to recognize it |
|-----|----------------|---------------------|
| Running app (Vercel Functions) | **Pooled** | Host contains `-pooler` |
| `manage.py migrate` (and other DDL) | **Direct** | Host has **no** `-pooler`. Often `DATABASE_URL_UNPOOLED` or `POSTGRES_URL_NON_POOLING` |

Production uses `CONN_MAX_AGE=0` so a serverless invocation does not hold a
pooled slot after it returns. Local still uses `CONN_MAX_AGE=600`.

Migrate from a machine that can reach Neon. Use the **unpooled** URL from
Vercel production env (see **Local vs Production databases**), not a string
copied from the Neon console:

```powershell
cd backend
$env:DJANGO_SETTINGS_MODULE = "config.settings.prod"
$env:DATABASE_URL = "<direct Neon URL>?sslmode=require"
$env:DB_SSL_REQUIRE = "True"
$env:SECRET_KEY = "<production secret>"
.\venv\Scripts\python manage.py migrate
```

---

## Environment variables — backend Vercel project

Names are exactly what the Django settings read.

### You provide (required)

| Name | Description |
|------|-------------|
| `SECRET_KEY` | Django secret. Required; production refuses to start without it. Generate a long random value. |
| `DATABASE_URL` | Neon **pooled** URL (`-pooler` host) with `sslmode=require`. If you use the Vercel Neon integration this is often injected for you — still confirm it is the pooled string. |
| `DB_SSL_REQUIRE` | Set to `True`. |
| `DJANGO_SETTINGS_MODULE` | Set to `config.settings.prod`. (`VERCEL=1` also makes `manage.py` default to prod.) |
| `CORS_ALLOWED_ORIGINS` | Exact frontend origin(s), comma-separated, **https**, no trailing slash. Example: `https://your-app.vercel.app`. Custom domains belong here. |
| `CRON_SECRET` | Random string, ≥16 characters. Vercel Cron sends it as `Authorization: Bearer <CRON_SECRET>` to `/api/internal/send-reminders/`. |

### You provide when you have them (not optional for a real launch)

| Name | Description |
|------|-------------|
| `ALLOWED_HOSTS` | Defaults to `.vercel.app,localhost,127.0.0.1`. Add your API custom domain: `.vercel.app,api.example.gov`. |
| `CSRF_TRUSTED_ORIGINS` | Defaults to the same list as `CORS_ALLOWED_ORIGINS`. Set only if you need a different set (must include `https://`). |
| `AI_PROVIDER` | `local` (no key) or `openai`. |
| `AI_API_KEY` | Required for `AI_PROVIDER=openai`. **Never** put this on the frontend project. |
| `AI_MODEL` | Chat model id when using OpenAI, e.g. `gpt-4o-mini`. |
| `AI_BASE_URL` | Default `https://api.openai.com/v1`. |
| `AI_ENABLED` | Default `true`. |
| `TIME_ZONE` | Default `Asia/Gaza`. |
| `MAX_UPLOAD_SIZE_MB` | Default `20`. |

### Media — Cloudinary (you provide after creating an account)

Local disk **does not persist** on Vercel. Leave these unset until you have a
Cloudinary cloud; then set **either** `CLOUDINARY_URL` **or** the three
`CLOUDINARY_CLOUD_NAME` / `CLOUDINARY_API_KEY` / `CLOUDINARY_API_SECRET`
variables. The official Cloudinary Python SDK reads both forms. Prefer the
single `CLOUDINARY_URL` value from the Cloudinary dashboard.

A free Cloudinary account is enough to start. The Free plan is currently
**25 credits per month** (credits are shared across storage, bandwidth, and
transformations — roughly 1 credit = 1 GB storage or 1 GB bandwidth or 1,000
transformations). Confirm [Cloudinary's current free tier](https://cloudinary.com/pricing)
before relying on this in production; limits change.

PDFs and other non-image evidence upload as Cloudinary `raw` resources, not
as images. Size and type are still enforced by `MAX_UPLOAD_SIZE_MB` and
`ALLOWED_UPLOAD_EXTENSIONS` before anything is sent to Cloudinary.

| Name | Required? | Description |
|------|-----------|-------------|
| `CLOUDINARY_URL` | Yes, unless using the three-part form | `cloudinary://<api_key>:<api_secret>@<cloud_name>` |
| `CLOUDINARY_CLOUD_NAME` | Yes, if not using `CLOUDINARY_URL` | Cloud name from the dashboard |
| `CLOUDINARY_API_KEY` | Yes, if not using `CLOUDINARY_URL` | API key |
| `CLOUDINARY_API_SECRET` | Yes, if not using `CLOUDINARY_URL` | API secret |

Do not put Cloudinary secrets on the frontend Vercel project.

### Generated for you (do not invent values)

| Name | Who sets it | Description |
|------|-------------|-------------|
| `VERCEL` | Vercel | `1` on Vercel builds/runtime. Switches `manage.py` to prod settings. |
| `VERCEL_URL` | Vercel | Deployment host without scheme. Not read by this app (ALLOWED_HOSTS uses `.vercel.app`). |
| `VERCEL_ENV` | Vercel | `production` / `preview` / `development`. |
| `DATABASE_URL` | Neon integration, if attached | Prefer the **pooled** URL for the running app. |
| `DATABASE_URL_UNPOOLED` / `POSTGRES_URL_NON_POOLING` | Neon / Vercel Neon | Direct URL for `migrate` only. **Not** read by Django unless you copy it into `DATABASE_URL` for that command. |

Preview frontend URLs on `*.vercel.app` are allowed by CORS regex. A custom
frontend domain is **not** — it must be in `CORS_ALLOWED_ORIGINS`.

---

## Environment variables — frontend Vercel project

| Name | Who | Description |
|------|-----|-------------|
| `NEXT_PUBLIC_API_URL` | **You provide** | Backend origin, no trailing slash, e.g. `https://your-api.vercel.app`. Inlined at **build** time. The Vercel build fails if this is missing. Locally it defaults to `http://127.0.0.1:8000`. |
| `VERCEL` | Vercel | Set automatically. Used to refuse a localhost API fallback. |
| `NODE_ENV` | Vercel / Next.js | `production` on deploy. |

Do not add `AI_API_KEY`, `SECRET_KEY`, `DATABASE_URL`, `CRON_SECRET`, or
Cloudinary credentials to the frontend project.

---

## Daily reminders

`python manage.py send_reminders` is unchanged for local/manual use.

Vercel Cron (`backend/vercel.json`) **GET**s
`/api/internal/send-reminders/` at `0 4 * * *` (04:00 **UTC** daily ≈ 06:00
or 07:00 `Asia/Gaza`). Hobby plans allow one run per day.

The endpoint returns 401 unless `Authorization: Bearer <CRON_SECRET>` matches.
It is never public. The job is idempotent.

Since Raqeeb V2 the engine **catches up**: if a day is missed, the next run
sends the latest reminder that is due for each case and recipient and records
earlier ones as superseded (never a burst, never a stale "days left"). Every
milestone is recorded in `ReminderDispatch`, so a reminder is never repeated —
even if the user deleted its notification. Each run is logged in
`ReminderRun`; the audit reminder settings page shows the last run and warns
when no run has succeeded for 36 hours.

### Default reminder rules for an existing municipality

New municipalities get the default schedule automatically, including the
department-head reminders added in V2 (−3, 0, +3, +7 days). Existing
municipalities are **not** changed by the deployment. To add only the missing
default rules (never editing or removing rules an administrator configured):

```bash
# 1. Preview — changes nothing
python manage.py ensure_reminder_defaults
# 2. Apply when satisfied (optionally one municipality)
python manage.py ensure_reminder_defaults --apply
python manage.py ensure_reminder_defaults --municipality "بلدية البيرة" --apply
```

Run it with production settings and `DATABASE_URL` only after the V2
migrations are applied, and only when you decide to.

---

## Static files

Vercel collects static files at build (`STATIC_ROOT` is `backend/staticfiles`)
and serves `/static/` from the CDN (admin, DRF browsable API, Spectacular).
WhiteNoise is installed for `vercel dev` and any WSGI host.

---

## Suggested order

1. Neon database + pooled/direct URLs.
2. Backend Vercel project env (required table) + deploy.
3. `migrate` on the **direct** URL.
4. Frontend Vercel project: `NEXT_PUBLIC_API_URL` = backend origin + deploy.
5. Set backend `CORS_ALLOWED_ORIGINS` to the frontend origin; redeploy backend
   if the value was empty on first deploy.
6. Provision Cloudinary; set `CLOUDINARY_URL` (or the three-part vars);
   redeploy backend.
7. Confirm Cron in the Vercel dashboard (production only) and that
   `CRON_SECRET` is set.

---

## Releasing Raqeeb V2 (checklist)

V2 adds no environment variables and only additive migrations.

1. **Review and CI** — merge `feature/raqeeb-v2` only with CI green
   (backend check, migrations check, contract check, tests; frontend lint,
   types, unit tests, build; Playwright desktop + mobile).
2. **Backup** — create a Neon branch (or snapshot) of production first.
3. **Migrate** — with the **direct** URL: `python manage.py migrate`
   (applies `notifications.0002` and `notifications.0003`; both additive).
4. **Deploy the backend first**, then the frontend: the V2 frontend reads
   the new `workflow` block, `/api/dashboard/` v2 and `/api/nav-counts/`.
5. **Verify** as each role: sign-in lands on the role home; a case opens
   with its action card (desktop) and on a phone (status card, tabs, sheet);
   the register filters by "waiting on"; Settings → Reminders shows the
   engine status. Next morning: the cron run appears there.
6. **Optional** — add the default department-head reminder rules to the
   existing municipality: `ensure_reminder_defaults` (preview), then
   `--apply`, only when decided.
7. **Confirm** `NEXT_PUBLIC_ENABLE_DEMO_LOGIN` and `NEXT_PUBLIC_DEMO_PASSWORD`
   are **not** set on the production frontend (see
   [docs/security-deferred.md](docs/security-deferred.md), S3).

Rollback: redeploy the previous backend and frontend builds. The two
migrations can stay (they add tables, a column and an index that V1 does not
use) or be reversed with `migrate notifications 0001`.


---

## Releasing QA round 3 (`fixes/qa-round-3`)

Every operational step of this release is here (FIXES.md and FIX-PROGRESS.md
are working notes and are not in the repository). The short checklist is at
the end: [Deploy checklist](#deploy-checklist-qa-round-3).

### Files on Cloudinary (delivery types, `secure_media`)

Files uploaded before the S6 change are stored with Cloudinary's public
`upload` type: their plain CDN URL (`res.cloudinary.com/...`) serves them to
anyone who has it. Newer files are `private`. The app always hands out a
signed link that expires (`CLOUDINARY_SIGNED_URL_SECONDS`, 300 s), for the
type the file really has.

The type of each file is stored in the database (`core_mediaasset`, migration
`core.0003`): recorded at upload, by `secure_media`, and the first time a
legacy file (no row yet) is opened. Opening a file therefore calls the
rate-limited Cloudinary Admin API at most once per legacy file, never on
every open. If Cloudinary cannot be asked (rate limit, network) the user sees
"The file storage is temporarily unavailable, try again" (HTTP 503,
`file_temporarily_unavailable`), never a broken download. Deleting a file
destroys it with its real type; a delete that finds nothing is logged
(`cloudinary_delete_not_found`), and a delete that could not reach
Cloudinary is logged with the file name (`evidence_storage_delete_failed`).

Run these in order, from a shell with the production backend variables and
the **direct** database URL (the command reads the database and calls
Cloudinary; it never deletes anything):

1. Deploy (migrations applied, see the checklist).
2. Open one **old** evidence file in the app (for example an attachment
   uploaded before S6). It must open.
3. `python manage.py secure_media --dry-run` — one line per referenced file:
   `exists  public (upload)`, `exists  private` or `MISSING`, then a summary
   (`N to change, N already private, N missing`). It changes nothing.
4. Read the `MISSING` list: those files are referenced by the database but
   not in Cloudinary; the app shows them as "file unavailable". Re-upload them
   from the original source if they matter.
5. `python manage.py secure_media --apply` — converts every public file to
   private and writes each one to the manifest (`core_mediaconversion`). It
   prints `changed= already= missing= failed=`. A `failed` count (rate limit,
   network) is safe: run `--apply` again later; it is idempotent.
6. `python manage.py secure_media --dry-run` again: every file is `exists
   private` (or `MISSING`), `0 to change`.
7. Open the same old file and one new file in the app: both open. The old
   file's `res.cloudinary.com/.../upload/...` URL no longer serves it.

Rollback: `python manage.py secure_media --revert` (dry run, lists the
manifest), then `--revert --apply`. It restores ONLY the files in the
manifest to public; a file that was private from the start stays private.
Running it twice changes nothing. To make new uploads public as well, set
`CLOUDINARY_DELIVERY_TYPE=upload` and redeploy.

### Cache backend (Vercel serverless)

Production must use the shared database cache (the default in
`config/settings/base.py`: `DatabaseCache`, table `core_cache`, created by
`core.0002`). Do **not** set `CACHE_BACKEND=locmem` on Vercel: every
serverless instance would then keep its own cache, and the login/AI throttles
would stop being real limits. Correctness never depends on the cache: the
file delivery type lives in the database, and the cache only remembers a
missing file for 60 seconds.

### Deploy the backend and the frontend together

The verification form now sends the six criteria, and the server requires
them for a Sufficient decision. Deploy the backend and the frontend in the
same window, then ask Internal Audit to reload any open case page. A page
loaded before the release gets a translated "This page is out of date"
message with a Reload button (`client_out_of_date`); nothing is recorded.

### Security headers, CSP reports, admin path

- **CSP reports.** Pages send a Report-Only Content-Security-Policy whose
  violations are posted to the backend (`/api/csp-report/`, no login,
  throttled by `THROTTLE_CSP_REPORT`, default `60/min`). Read them in the
  backend project's logs: search `csp_violation`. Details, the full policy and
  the steps to enforce it: [docs/security-csp.md](docs/security-csp.md).
- **`NEXT_PUBLIC_API_URL` is required at build time on Vercel.** A frontend
  build without it (or with a value that is not a URL) now fails with a clear
  message instead of shipping a policy without the API origin.
- **No iframes.** `frame-ancestors 'none'` and `X-Frame-Options: DENY` are
  enforced: the app can no longer be embedded in another site (a municipal
  portal or intranet page). Link to it instead.
- **`DJANGO_ADMIN_PATH`** (backend, optional). The Django admin's URL prefix.
  Unset: `admin/`, exactly as before. To move it off the well-known path set
  e.g. `DJANGO_ADMIN_PATH=staff-7f3k/` and redeploy; the admin is then only at
  `/staff-7f3k/`. Do not put it under `api/` (API responses get a strict CSP
  that the admin pages cannot run under). The admin login is still the
  protection; the path only reduces noise from scanners.

### Follow-up reports: reconstructed rows (behaviour change, no action)

A follow-up report for a past period is computed from the audit trail. Some
legacy records have incomplete history; for them the report falls back to:
the report's issue entry, then the record's creation date (issue date); the
next change's previous status, then the current status (status at that date);
and the plan row's date when no plan submission was recorded after the period
(plan date). Such rows are now marked **Reconstructed** in the report (with the
reasons on hover) and counted in a footnote. Regenerating a past period can
therefore differ from a copy exported before this release, for those rows
only. Tell report readers (user notes: [docs/release-notes-qa3.md](docs/release-notes-qa3.md)).

### Deploy checklist (QA round 3)

No new required environment variable. Optional: `DJANGO_ADMIN_PATH`,
`THROTTLE_CSP_REPORT`. Additive migration: `core.0003` (two new tables).

1. **Backup**: create a Neon branch (or snapshot) of production.
2. **Check the frontend project** has `NEXT_PUBLIC_API_URL` (the backend
   origin): the build now fails without it.
3. **Migrate** with the **direct** URL: `python manage.py migrate`
   (applies `core.0003_media_delivery_registry`).
4. **Deploy the backend and the frontend together** (same window).
5. **Tell Internal Audit to reload** any open case page (a stale page shows
   "This page is out of date" with a Reload button; nothing is recorded).
6. **Files**: run the `secure_media` order above (open one old file → dry run
   → read MISSING → `--apply` → dry run → open old and new files).
7. **Verify as each role**: sign in; open a case; Internal Audit records a
   verification (Sufficient is available only with six Yes) and, on a case in
   closure review, sees "Return to evidence verification"; the reports
   register shows a table on a 1280 px wide window; a follow-up report shows
   "Reconstructed" rows only where history is incomplete.
8. **CSP reports**: the next day, search the backend logs for
   `csp_violation`; expect `script-src-elem blocked=inline` only
   ([docs/security-csp.md](docs/security-csp.md)).
9. **Confirm** `CACHE_BACKEND` is not `locmem` and the demo-login variables are
   not set on the production frontend.

Rollback: redeploy the previous backend and frontend builds. `core.0003` can
stay (unused tables) or be reversed with `python manage.py migrate core 0002`.
If `secure_media --apply` ran, `secure_media --revert --apply` restores exactly
the files it changed.
