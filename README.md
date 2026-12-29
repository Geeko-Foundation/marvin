# Marvin - Travel Support Program (TSP)

Marvin is a Django web application for managing travel support requests: speakers apply for event reimbursement, committee members review and approve requests, and finance staff process payments. It includes a requestor signup wizard, Wise sandbox integration for banking verification, a pluggable payments module, and optional browser push notifications.

## Tech stack

- **Python 3.13+** (tested with 3.13)
- **Django 6.x**
- **SQLite** (default, development) or **PostgreSQL** (production)
- **django-tables2** - searchable data tables
- **django-webpush** - browser push notifications (opt-in)
- **DaisyUI / Tailwind** - UI styling (via templates)
- **Wise API** - sandbox recipient verification and payment initiation

## Project structure

```
marvin/           Django project settings and shared utilities
  audit.py        Abstract AuditModel (created_at, updated_at, created_by, changed_by)
profile/          User profiles, groups/permissions, Wise onboarding, push notifications
tsp/              Travel requests, events, expenses, documents, reports, search
payments/         Payment gateway plugin (Wise API, Wise CSV, manual transfer)
templates/        HTML templates
static/           CSS, images
media/            Uploaded receipts and forms, under media/events/<event>/<request>/ (created at runtime)
logs/             Application logs (e.g. Wise API)
```

### Django apps

| App | Purpose |
|-----|---------|
| `profile` | `UserProfile`, role groups/permissions, signup/onboarding, Wise recipient services, push notification preferences |
| `tsp` | Events, travel requests, expenses, documents, state machine, dashboards, search |
| `payments` | Gateway-agnostic payment records and finance processing UI |
| `funds` | Money held per event: accounts, an append-only ledger, inbound donations, reconciliation. Provider-neutral and independent of `tsp` (see Funding below) |
| `webpush` | Third-party app - browser subscription storage and service worker (via django-webpush) |

All domain models in `profile`, `tsp`, and `payments` inherit from `AuditModel`, which adds automatic timestamp and user tracking on every save:

- `created_at` - set when the record is first saved
- `updated_at` - updated on every save
- `created_by` / `changed_by` - populated from the logged-in user via `AuditUserMiddleware`

These fields are defined once in `marvin/audit.py`; concrete models inherit them without re-declaring them in each `models.py`.

## Prerequisites

- Python 3.13 or newer
- `pip` and `venv`

## Quick start

### 1. Clone the repository

```bash
cd marvin
```

### 2. Install dependencies

**Recommended - [uv](https://github.com/astral-sh/uv):**

```bash
uv sync
```

This reads `pyproject.toml` and installs the exact versions pinned in `uv.lock` (Django, django-tables2, django-webpush, python-dotenv, requests, and their transitive deps).

**Alternative - pip:**

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Install **all** dependencies before running the server. Missing packages such as `django-tables2` or `django-webpush` cause startup failures.

### 3. Configure environment (optional)

```bash
cp .env.example .env
# edit .env for production; dev defaults in settings.py work without this
```

### 4. Run migrations

```bash
uv run python manage.py migrate
# or, with an activated venv: python manage.py migrate
```

### 5. Load demo data

```bash
uv run python manage.py seed_data
```

`seed_data` loads users, groups, profiles, and events from `tsp/fixtures/initial.json` and sets every user's password to **`demo`**. On a non-empty database it only resets passwords; pass **`--force`** to flush and reload demo data from scratch.

Alternatively, create a superuser manually. Enter your email address when it asks for a username, since that is what you sign in with:

```bash
python manage.py createsuperuser
```

### 6. Start the development server

```bash
uv run python manage.py runserver
```

Open [http://127.0.0.1:8000/login/](http://127.0.0.1:8000/login/) in your browser.

## Demo accounts

After seeding, all users share the password **`demo`**. Sign in at `/login/` with the email address and password.

| Email | Role | Notes |
|-------|------|-------|
| `admin@example.com` | TSP Committee, staff / superuser | Full Django admin access |
| `douglas@example.com`, `jane@example.com`, `patrickf@geekos.org` | Requester | Can submit travel requests; seeded with requests in several states |
| `finance@example.com` | Finance | Can process reimbursements |
| `superuser@example.com` | Requester, staff / superuser | Can skip Wise banking during onboarding |

## URLs

| URL | Description |
|-----|-------------|
| `/login/` | Application login (email + password) |
| `/signup/` | New requestor registration wizard |
| `/` | Role-based dashboard |
| `/profile/` | Personal profile, banking metadata, push notification settings |
| `/events/` | Browse and manage events |
| `/search/` | Search events (all users); search users (staff only) |
| `/requests/new/` | Create a travel request |
| `/reports/` | TSP reports (committee/finance) |
| `/payments/` | Finance payment queue |
| `/webpush/` | Push subscription endpoints and service worker |
| `/admin/` | Django admin (separate login at `/admin/login/`) |

## User roles

Roles are implemented as Django auth **groups** with custom permissions on `profile.UserProfile`:

- **Requester** - submit travel requests, complete profile and Wise onboarding
- **TSP Committee** - review, approve, reject, and manage events
- **Finance** - view reports and process reimbursements

Groups are created automatically after migrations via `profile.groups.ensure_groups()`.

## Wise integration (optional)

Wise runs in **sandbox mode** by default in development. `marvin.prod_settings` switches to the live API unless `WISE_API_SANDBOX=true` is set. Banking account numbers are sent to Wise only during verification - they are not stored in Marvin.

Staff and superusers may **skip Wise banking** during signup and complete it later from their profile.

Set `USE_WISE=false` to run without Wise at all. Sign-up then ends after the profile step, the Wise pages and webhook are switched off, and finance records payments made outside the app with the manual gateway.

`marvin/settings.py` still carries a published sandbox token as a fallback, so a deployment must set its own `WISE_API_TOKEN`. The published token should be treated as compromised.

Environment variables:

```bash
export WISE_API_TOKEN=your-token
export WISE_API_PROFILE_ID=          # auto-resolved when empty
export WISE_API_SANDBOX=true
export WISE_SOURCE_CURRENCY=EUR
```

Wise API activity is logged to the console and `logs/wise.log`.

### Wise webhooks

Marvin receives Wise notifications at `POST /payments/webhooks/wise/` (route `payments:wise_webhook`). Subscriptions are made once per environment (sandbox and live are separate) with the `wise_subscribe` command, or by hand in Wise's Developer Hub.

```
python manage.py wise_subscribe --url https://your.domain/payments/webhooks/wise/          # dry run: shows what it would create
python manage.py wise_subscribe --url https://your.domain/payments/webhooks/wise/ --apply  # creates the missing ones
python manage.py wise_subscribe --list                                                    # what Wise has
python manage.py wise_subscribe --delete ID --apply                                       # remove one
```

It creates one subscription per event below (Wise allows one event type each), skips any that already exist for that address, and stops at the first refusal Wise gives. Wise sends a test notification to the address as each is created. The address must be a public HTTPS domain (no port, query string or IP address). Without `--url` it uses `SITE_BASE_URL`.

1. Your site must be reachable over **public HTTPS**. The sandbox cannot call `localhost`.
2. Subscribe (the command above does this) to:

   | Event | What Marvin does |
   |-------|------------------|
   | `transfers#state-change` | Refreshes the outbound payment's state |
   | `incoming-transfer#credited` | Reads the incoming transfer back from Wise and records the donation (then matches and sweeps it) |
   | `balances#update` | Re-reads that balance's statement and compares the balance with the ledger |
   | `account-details-payment#state-change` | Same as `balances#update` |

3. Set `WISE_WEBHOOK_PUBLIC_KEY` to the signing key Wise publishes **for that environment**. Without it the endpoint answers 503; a request that is unsigned or wrongly signed is refused and records nothing.

A webhook is only a prompt to look. Marvin reads the payment or balance back from Wise, so a replayed or forged call cannot create money, and a repeat is harmless. Wise documents `balances#update` as sent "every time a multi-currency account is credited or debited", with no exception for the Wise app, so a move made there should arrive. This is **not yet confirmed in practice**; the *What the provider has reported* list on the Reconciliation tab shows what has actually arrived, and the weekly reconciliation (below) is the safety net either way.

Each such notification is kept with its details (credit or debit, amount, balance afterwards, Wise's label and reference) and checked against Marvin's ledger. If no ledger entry accounts for it, money moved without Marvin and finance and the committee are alerted straight away; it is also named on the disagreement line. Moves on the main balance are listed but never raised, because finance also uses Wise's app there.

## Funding (the `funds` app)

Finance and the committee see **Funding** in the left navigation. Everything is a ledger: rows are never edited or deleted, and a correction is a new row.

- **Set up event funding** (finance): a short wizard that picks the main account, opens the event's account at the provider, and funds it. The account is named like `DE-EUR:opensuse-conference` (country, currency, event name when it was opened); the name does not follow later renames. Closing an event's account is on its page and sweeps what is left back to the main account.
- **Funding Pools**: reusable account details for events that take donations (USD, GBP and EUR only; 10 per currency). Create one with *Create Inbound Funding Pool*. *Add an account that has bank details* puts an existing account into the pool, for example the one of a finished event once it is closed here: it is renamed to the next free name (`Pool EUR 02`), rests for 45 days and then serves another event. Do not delete an account that has bank details at the provider, because they cannot be brought back. Donors write the event's reference (shown on its page, like `EVT0042-2`). A payment is matched to the event only when the account, dates and reference agree; anything else waits in **Suspense** for a person. Matched donations are moved into the event's account (**sweep**), converted if the currencies differ.
- **Budget**: where the event has a budget, its account page shows funded money, other money (donations) and what is still to cover. Funding past the budget (donations count) warns and needs a tick; an excess caused by funding can be returned to the main account in one step, while excess from donations is simply shown. `FUNDS_EVENT_BUDGET` names the host function that supplies the budget.
- **Reconciliation**: the ledger is compared with the provider's balances weekly, and on each balance notification. Every credit and debit the provider reports is listed, and one Marvin did not make (for example money moved in the provider's own app) raises an alert at once. A difference is never corrected silently: it leaves a *disagreement* line on the account's ledger, alerts finance and the committee, and stays open until finance corrects it with a reason, which adds a *correction* line.

Settings (`marvin/settings.py`): `FUNDS_PROVIDERS`, `FUNDS_INBOUND_ENABLED` (matching, sweeping and pools; environment variable of the same name), `FUNDS_SWEEP_RUN_LIMIT` (cap per currency per sweep run, for the first live runs), `FUNDS_INBOUND_CURRENCIES`, `FUNDS_POOL_SLOTS`, `FUNDS_WINDOW_DAYS` (45: how long after an event donations are accepted and an account rests before reuse), `FUNDS_RECONCILE_DAYS`. Where `funds` needs something only `tsp` knows (events, budgets, open payments, account names) it calls a function named in `FUNDS_EVENTS`, `FUNDS_INBOUND_EVENTS`, `FUNDS_CLOSE_CHECKS` or `FUNDS_ACCOUNT_NAME`.

Commands (all safe to repeat): `funds_event open|fund|close`, `funds_main <provider> [--use ID]`, `funds_pool assign|process`, `funds_sweep [--dry-run] [--if-due]`, `funds_reconcile [--if-due]`, `funds_sync` (manual statement file). `marvin-housekeeping.service` runs `funds_pool process` hourly, and `funds_sweep` and `funds_reconcile` once a week (`--if-due`).

Wise-only behaviour lives in `payments/gateways/wise_funds.py`. Several Wise calls here (account details for an event account, converting between balances with a personal token, statements) are **not yet proven against Wise**; run `funds_sweep --dry-run` and a small supervised transfer first. `todo/event-funds-and-inbound-payments.md` has the detail.

## Push notifications

Marvin uses [django-webpush](https://github.com/safwanrahman/django-webpush) for browser push notifications. Users opt in from **Profile → Push Notifications**.

1. Check **Enable push notifications** and save.
2. Click **Subscribe to Push Messaging** and allow browser permission.

Notifications are only sent to users who have opted in and subscribed a browser. Disabling push in the profile removes stored subscriptions.

Dev VAPID keys are included in settings. They are public, so anyone with the repository could send pushes to a deployment that uses them. For production, generate your own (see `.env.example`) and set:

```bash
export VAPID_PUBLIC_KEY=...
export VAPID_PRIVATE_KEY=...
export VAPID_ADMIN_EMAIL=admin@yourdomain.com
export WEBPUSH_APP_BASE_URL=https://yourdomain.com
```

### Events that send push notifications

| Event | Who is notified |
|-------|-----------------|
| Request submitted | TSP Committee |
| Request approved | Requester |
| Request rejected | Requester |
| Request accepted | Requester (reminder to upload documents) |
| Submitted for payment | Finance |
| Payment processed (paid) | Requester |
| Request cancelled | Other party (committee or requester) |
| New comment on a request | Other party |

Planned: missing-documents reminders, Wise verification failures, new events opened for applications.

## Common management commands

```bash
python manage.py migrate              # Apply database migrations
python manage.py seed_data            # Load demo fixture + set password "demo"
python manage.py seed_data --force    # Flush DB and reload demo data
python manage.py check                # Validate project configuration
python manage.py check --deploy       # The same plus what a live site needs, such as the signing key
python manage.py funds_reconcile      # Compare the ledger with the provider (see Funding)
python manage.py daily_backup         # Make today's backup, if there is none yet (see Backups)
python manage.py runserver            # Start dev server
```

## Rebranding for another organisation

Nothing about the name or colours is baked into the templates. A fork sets these
in `.env` and changes nothing else:

```bash
BRAND_APP_NAME=Wanderer
BRAND_ORG_NAME=GNOME Foundation
BRAND_TAGLINE=Conference Travel Subsidy
BRAND_THEME_LIGHT=emerald
BRAND_THEME_DARK=forest
BRAND_SOURCE_URL=https://github.com/gnome/wanderer
```

The two theme values are [daisyUI theme names](https://daisyui.com/docs/themes/).
Only themes listed in `css_build/app.css` are in the stylesheet, so add the pair
there and rebuild it (see `css_build/README.md`). The light and dark toggle keeps
working with whichever pair you choose.

## Environment variables

Configuration uses [python-dotenv](https://github.com/theskumar/python-dotenv). Values are read from the environment, or from a `.env` file at the project root (gitignored). On a host such as Railway, set them as service variables instead. `.env.example` lists every one with notes.

```bash
cp .env.example .env
```

Without them, `marvin/settings.py` falls back to **dev/test defaults** (insecure `SECRET_KEY`, Wise sandbox token, dev VAPID keys, SQLite). These are for local development only.

There are two settings modules:

- `marvin.settings` (the default) is for development and tests.
- `marvin.prod_settings` builds on it for production: `DEBUG` off, HTTPS only, two-step sign-in enforced, the live Wise API, and WhiteNoise compressed static files. It refuses to start without a real `DJANGO_SECRET_KEY` and a public `ALLOWED_HOSTS`. Select it with `DJANGO_SETTINGS_MODULE=marvin.prod_settings`.

| Variable | Purpose |
|----------|---------|
| `DJANGO_SETTINGS_MODULE` | `marvin.prod_settings` in production |
| `DJANGO_SECRET_KEY` | Django signing key (required in production) |
| `DEBUG` | `true` / `false` (always off in production) |
| `ALLOWED_HOSTS` | Comma-separated hostnames (required in production) |
| `CSRF_TRUSTED_ORIGINS` | Defaults to `https://` plus each public `ALLOWED_HOSTS` entry; set it only for plain http or a non-standard port |
| `DATABASE_USER`, `DATABASE_PASSWORD` | PostgreSQL credentials in production (see PostgreSQL) |
| `DATABASE_NAME`, `DATABASE_HOST`, `DATABASE_PORT` | Only when they differ from `marvin`, `localhost`, `5432` |
| `MEDIA_ROOT` | Where uploaded documents are stored |
| `BACKUP_S3_BUCKET`, `BACKUP_S3_ENDPOINT`, `BACKUP_S3_REGION`, `BACKUP_S3_ACCESS`, `BACKUP_S3_SECRET` | Where the daily backups go (see Backups); none are made without a bucket |
| `BACKUP_S3_LOCATION` | The folder in the bucket, such as `marvin/prod`; each server needs its own (see Backups) |
| `BACKUP_GPG_RECIPIENT` | The key the backups are encrypted for |
| `EMAIL_HOST`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL` | SMTP mail (STARTTLS on port 587) |
| `SITE_BASE_URL` | Public site URL for links in emails |
| `USE_WISE` | `false` runs without Wise: no bank step at sign-up, payments recorded by hand |
| `WISE_API_TOKEN` | Wise API bearer token |
| `WISE_API_SANDBOX` | `true` for sandbox, `false` for live |
| `WISE_WEBHOOK_PUBLIC_KEY` | Wise's signing key for this environment (see Wise webhooks); newlines may be written `\n` |
| `FUNDS_INBOUND_ENABLED` | `true` / `false`: match, sweep and pool inbound donations |
| `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` | Web push keys |
| `WEBPUSH_APP_BASE_URL` | Public site URL for notification links |
| `TWO_FACTOR_ENFORCED` | Require two-step sign-in (on in production) |
| `AGREEMENT_SIGNING_KEY`, `AGREEMENT_SIGNING_CERT` | Seal the signed agreements. `python manage.py make_signing_cert` prints both lines (required in production: without them nobody can submit a claim) |

## PostgreSQL

Development (`marvin.settings`) uses SQLite and needs no setup. Production (`marvin.prod_settings`) uses PostgreSQL. Its `DATABASES` block in `marvin/prod_settings.py` points at database `marvin` on `localhost:5432`, so `.env` usually needs only the credentials:

```bash
DATABASE_USER=marvin
DATABASE_PASSWORD=yourpassword
```

Set `DATABASE_NAME`, `DATABASE_HOST` or `DATABASE_PORT` only when they differ. `DATABASE_URL` is not read.

CI runs the whole test suite against both SQLite and PostgreSQL. To run it against PostgreSQL locally, create a `marvin` database and user with password `marvin`, then:

```bash
DJANGO_SETTINGS_MODULE=marvin.ci_settings python manage.py test
```

### Backups

Once a day, `manage.py daily_backup` puts an encrypted copy of the database and of the uploaded files in an S3 bucket and keeps the newest 30 of each. `marvin-housekeeping.service` runs it every hour: the first run after midnight makes the copy, and a failed one is tried again an hour later. Superusers get an email when it fails, at most once a day. Nothing happens until `BACKUP_S3_BUCKET` is set, and nothing is ever uploaded unencrypted.

The server needs `gpg` and `pg_dump` (the version of the database or newer). To set it up:

1. On your own computer, not on the server, make a key: `gpg --quick-generate-key marvin-backups default default never`. Without its private half nobody can read the backups, so keep a copy of it somewhere safe.
2. Export the public half with `gpg --armor --export marvin-backups > marvin-backups.asc`, copy that file to the server and run `gpg --import marvin-backups.asc` there, as the user Marvin runs as.
3. Make a private bucket and set the `BACKUP_S3_*` values and `BACKUP_GPG_RECIPIENT=marvin-backups` in `.env`. Give each server its own folder in `BACKUP_S3_LOCATION`, such as `marvin/prod` and `marvin/test`: a server takes every backup in the folder for its own, so with a shared one it skips its backup when another server has made one that day.
4. Run `python manage.py daily_backup`, then `python manage.py listbackups`.

To restore, on a machine that has the private key and the same `BACKUP_S3_*` values, with an empty database (each command asks for the passphrase of the key):

```bash
python manage.py dbrestore --decrypt --uncompress
python manage.py mediarestore --decrypt --uncompress
```

`.env` is not in the backups. Keep a copy of it in a safe place too.

### Railway

1. Add a PostgreSQL database to the project.
2. On the web service, set `DJANGO_SETTINGS_MODULE=marvin.prod_settings`.
3. Set the database variables from the PostgreSQL service's reference variables:

   ```bash
   DATABASE_NAME=${{Postgres.PGDATABASE}}
   DATABASE_USER=${{Postgres.PGUSER}}
   DATABASE_PASSWORD=${{Postgres.PGPASSWORD}}
   DATABASE_HOST=${{Postgres.PGHOST}}
   DATABASE_PORT=${{Postgres.PGPORT}}
   ```

   Railway's host, port and database name differ from the defaults, so all five are needed here.
4. Attach a volume (for example at `/data`) and set `MEDIA_ROOT=/data/media`, or uploaded receipts and forms are lost on each deploy.
5. Set `DJANGO_SECRET_KEY`, `ALLOWED_HOSTS`, `SITE_BASE_URL`, the email variables, `WISE_API_TOKEN`, the VAPID keys and the two lines `python manage.py make_signing_cert` prints. Do not rely on the defaults in `marvin/settings.py`.
6. Set the start command to `python manage.py collectstatic --noinput && python manage.py migrate && python manage.py createcachetable && uvicorn marvin.asgi:application --host 0.0.0.0 --port $PORT --workers 1 --proxy-headers --forwarded-allow-ips='*'`. Production serves static files through a manifest, so pages fail to render if `collectstatic` has not run. The cache table holds the sign-in limits, so nobody can sign in without it; running the command again is harmless. Keep `--workers 1` unless `REDIS_URL` is set (a Redis server for the chat, see `chat/SETUP.md`): without it the chat keeps its live connections in memory, so a second worker would split the rooms. Uvicorn, not Gunicorn, serves the chat's WebSockets. Leave `loaddata` out: on a lasting database it would reset every record in the fixture on each deploy.
7. Load the starting data once, from the service's shell: `python manage.py loaddata tsp/fixtures/initial.json`.
8. Two-step sign-in is enforced in production, so every user sets it up at their first sign in.

## Development notes

- **Database:** SQLite file at `db.sqlite3` in the project root. Production uses PostgreSQL; see PostgreSQL above.
- **Uploaded files:** stored under `media/events/<event>/<request>/`, or `MEDIA_ROOT` when set. They are never served directly; downloads go through a permission check. After an event, `manage.py archive_event <id> --output DIR [--delete-files]` zips and clears them.
- **Static files:** served from `static/` during development.
- **Audit fields:** defined on abstract `AuditModel` in `marvin/audit.py`.
- **Login URLs:** the app uses `/login/` with the email address and password; Django admin uses `/admin/login/` separately.
- **Accounts are identified by email:** the email address is the username, so every account has a unique one, and changing the email moves the username with it. When creating an admin with `createsuperuser`, enter the email address as the username too.
- **UserProfile:** lives in the `profile` app (`profile.UserProfile`); database table remains `tsp_userprofile` for migration compatibility.

## getting keys etc
https://randomkeygen.com/vapid-key
https://randomkeygen.com/django-secret-key

## License

Marvin is free software under the [GNU Affero General Public License v3](LICENSE).
Because it runs as a web service, anyone using a deployment must be able to get
its source code. The terms, privacy policy and signed-in menu link to it; a fork that changes the
code sets `BRAND_SOURCE_URL` to its own repository.

## Further reading

See [PRD.md](PRD.md) for the full product requirements and architecture documentation.
