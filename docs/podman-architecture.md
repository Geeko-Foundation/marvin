# Podman architecture for Marvin

## Decision and scope

Run one rootless Podman-managed Django/Uvicorn instance on a Linux host. An **existing external TLS proxy** handles public traffic; an **existing external PostgreSQL** service stores application data. The proxy and database may be on this host or on other hosts, but provisioning either is outside this design. A systemd user Quadlet supervises the application; there is no Podman-managed proxy or database, orchestrator, high availability, or automatic scaling. A single-instance release may require downtime.

```mermaid
flowchart LR
    Client -->|HTTPS| Proxy[Existing TLS proxy]
    Proxy -->|restricted, protected connection| App[Rootless Podman: Uvicorn + Django]
    App -->|restricted connection, verified TLS across hosts| DB[Existing PostgreSQL]
    App --> Media[Private persistent uploads]
    App --> Journal[systemd journal]
```

This is a **design, not an implemented deployment**. The image, Quadlet, production settings changes, probes, secret delivery, and migration procedures below must be implemented and tested before use. The proxy and database operators own their availability, TLS, backups and access policies; the application operator coordinates with them.

## Current application constraints

| Area | Current behavior | Implementation needed |
| --- | --- | --- |
| Settings | `marvin/asgi.py` defaults to `marvin.settings`; `marvin/prod_settings.py` disables debug and validates the secret key and hosts. | Explicitly select `marvin.prod_settings` for **every** web and management process; fail closed on invalid production configuration. |
| Database | `marvin/settings.py` uses SQLite. Production only adds `CONN_MAX_AGE`; its PostgreSQL block is commented out. `marvin.utils.parse_database_url` is unused and does not preserve URL TLS options. The README's PostgreSQL instructions are therefore not sufficient for the current code. | Wire and validate PostgreSQL settings and verified TLS; keep SQLite for development. Do not silently fall back to SQLite in production. |
| Static files | Production uses WhiteNoise compressed manifest storage and disables finders. | Build CSS and run `collectstatic` before runtime; ship the resulting manifest and assets together in the image. |
| Uploads | `MEDIA_ROOT` defaults to `uploads/`. `tsp.views.document_download` checks login and ownership or committee status before opening a file. | Supply persistent private storage; never publish the uploads directory directly through the proxy or WhiteNoise. |
| Logs | Importing `marvin.settings` creates `logs/`; the `marvin.wise` logger also writes `logs/wise.log`, even with production's root console handler. | Change settings initialization and production logging so an unwritable application directory and read-only image work, and Wise logs reach stderr without a file handler. |
| Health | No dedicated health endpoint is defined in `marvin.urls`. Production redirects HTTP to HTTPS, and authentication/onboarding middleware can redirect requests. | Add narrowly scoped probes with explicit middleware, host and scheme behavior; do not assume an existing URL is a health check. |

Production also defaults to live Wise, enforced two-factor authentication and exchange-rate fetching. The base settings contain published development Wise and VAPID credentials. Explicitly configure integrations and reject development credentials when the corresponding feature is enabled. Never run `seed_data` automatically: it resets demo passwords and `--force` flushes data.

## Image and runtime

1. Build a versioned, immutable image from a pinned Python 3.13 base image and `uv.lock`, including the `postgres` extra (`psycopg`), Gunicorn and WhiteNoise. Build from a reviewed commit; record the source revision, image digest and lockfiles. Pin build tooling and base-image digests; rebuild for security updates.
2. In a separate Node build stage use the lockfile (`npm ci`) and `npm run build:css` from `package.json`. Copy the generated CSS into the Python build before collecting static files. Do not copy `node_modules` into the runtime image.
3. Run `collectstatic --noinput` in a build-only settings module matching production's static storage and URL settings, with explicit non-secret placeholder values where needed. It must not contact production services, require production credentials, or weaken runtime validation. Fail the build on collection or manifest errors. Copy the complete `STATIC_ROOT`, including its manifest and compressed files, into the final image.
4. Exclude `.env`, `db.sqlite3`, `uploads/`, `logs/`, local virtual environments, `node_modules`, and other secrets or local state from the build context; `.gitignore` alone does not provide container build exclusions. Do not put credentials in image layers, build arguments, source control, or build logs. Run as a fixed non-root container user, use a read-only root filesystem, and provide only required temporary writable space and the private media mount. Validate all required writable paths rather than making the application tree writable.
5. Start `uvicorn marvin.asgi:application --workers 1` with `DJANGO_SETTINGS_MODULE=marvin.prod_settings` explicitly set. Keep one worker: the chat keeps its live connections in an in-memory channel layer, so more workers would split the rooms. The proxy must forward WebSocket upgrades for `/ws/`. Configure timeouts and graceful shutdown based on measured load, and bound database connections accordingly. Send Uvicorn access/error logs and application logs to stdout/stderr without secrets, request bodies, authorization headers or sensitive personal data.

Install the future `.container` Quadlet in the service account's systemd user configuration. Pin its image by digest; declare the fixed user, read-only filesystem, mounts, secret mechanism, port binding, stop timeout, restart-on-failure policy and measured memory/CPU/process limits. Enable user lingering so the user manager runs after logout and starts at boot. Follow the installed Podman/systemd version's Quadlet and secret syntax rather than assuming a specific version. Record the runtime UID mapping, image digest and service configuration for recovery. A restart policy is not a readiness check; alert on repeated restarts or inability to start.

## Configuration and secrets contract

The following are **future implementation requirements**, not a claim that all variables are currently honored:

| Setting | Contract |
| --- | --- |
| `DJANGO_SETTINGS_MODULE` | Set to `marvin.prod_settings` for the server, migrations, checks and maintenance commands. |
| `DJANGO_SECRET_KEY` | Required unique, unguessable secret; reject missing, empty and published development keys. Maintain a documented rotation plan accounting for signed sessions and tokens. |
| `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` | Explicit production hostnames and HTTPS origins, respectively. Include the intended probe Host only if necessary; do not use wildcards merely to make probes work. |
| Database | Use `DATABASE_ENGINE=django.db.backends.postgresql`, `DATABASE_NAME`, `DATABASE_USER`, `DATABASE_PASSWORD`, `DATABASE_HOST`, and `DATABASE_PORT`; configure `DATABASE_CONN_MAX_AGE` to fit the server's connection budget. If `DATABASE_URL` is implemented, it is an alternative: it takes precedence over discrete connection fields, and conflicting inputs are rejected. Accept only PostgreSQL schemes in production and explicitly support or reject URL options rather than silently dropping them. |
| Database TLS | For remote PostgreSQL require certificate and hostname verification (`sslmode=verify-full`), a trusted CA and a hostname matching the certificate; supply a client certificate/key if the database requires them. Define validated settings or URL parameters for these options and mount trust material read-only. Same-host local transport still needs restricted access; enable verified TLS whenever the connection crosses hosts. |
| `MEDIA_ROOT` | Required absolute path inside the container, for example `/var/lib/marvin/uploads`, backed by the private persistent mount. |
| Integrations | Configure `WISE_API_TOKEN`, `WISE_API_PROFILE_ID`, `WISE_API_SANDBOX`, `WISE_SOURCE_CURRENCY` and `WISE_WEBHOOK_PUBLIC_KEY` as appropriate; configure `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_ADMIN_EMAIL` and `WEBPUSH_APP_BASE_URL` when push is enabled. Configure SMTP `EMAIL_HOST`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL` and `SITE_BASE_URL`, and `EXCHANGE_RATE_API_KEY` / `EXCHANGE_RATES_FETCH` when applicable. Explicitly disable unused integrations or reject missing required settings. Verify actual email delivery and the correct mail backend settings during implementation. |

Use a rootless Podman-compatible secret store or a host secret manager to mount individual secret files read-only, owned/readable only by the service identity. A small, audited entrypoint can read those files into the environment expected by existing settings and then `exec` Uvicorn; use the same mechanism for management jobs. Do not put secret values in Quadlet `Environment=` directives, command-line arguments, inspectable Podman environment metadata, logs, or image layers. File mounts and process environments are not protection against the host administrator or other processes with equivalent service-account privileges; restrict access to that account and the user manager. Keep non-secret configuration separately in a restricted environment/configuration file. Verify newline handling for PEM keys.

Provision, rotate and revoke database, Django, Wise, VAPID and SMTP credentials through their owning systems; update the mounted secret and restart the service, coordinating overlap where supported. Protect backups of any secret material separately; do not store them alongside application backups. A Django signing-key rotation must explicitly account for invalidated sessions, activation links and other signatures, or implement a controlled fallback-key period.

## Network and proxy trust boundary

- For a proxy on the same host, publish only a loopback address and port, for example `127.0.0.1:8000`; verify IPv4 and IPv6 bindings and firewall rules rather than assuming localhost blocks all local users. Only the proxy and trusted service-account operators may connect; use a Unix socket or additional host isolation if untrusted local users exist. If using a socket, define matching rootless UID/group permissions and proxy access.
- For a remote proxy, bind only a private interface, restrict ingress to proxy addresses, and protect the hop against interception and tampering. Use an authenticated encrypted private tunnel, or terminate authenticated TLS on the application side with a deliberately designed endpoint. Uvicorn's plain HTTP listener alone does not satisfy this requirement. Do not publish directly to the internet.
- The proxy terminates public HTTPS, sets a canonical allowed `Host`, strips client-supplied forwarding headers and replaces them with trusted values, particularly `X-Forwarded-Proto: https` for HTTPS requests. Restrict direct access to the application, because `SECURE_PROXY_SSL_HEADER` trusts that header and cannot independently identify the sender. Do not trust arbitrary forwarded host/client IP headers; specify any such trust explicitly. Test redirects, secure cookies, CSRF, HSTS and spoofed headers. Apply HSTS subdomain/preload settings only after confirming all affected domains support HTTPS.
- Restrict outbound access to the PostgreSQL endpoint and enabled services such as Wise, SMTP, push and exchange-rate providers. The database firewall and role must allow only this application's required access; use a separate migration role if practical. Verify database certificate hostname and CA rotation with the database owner. Configure proxy upload/request limits and timeouts to accommodate legitimate receipt uploads without allowing unbounded requests.

## Private data, logging and health

Mount a dedicated persistent volume or host directory at `MEDIA_ROOT`. Pre-create it with permissions matching the rootless container's actual mapped UID/GID; confirm write, read and delete access from that identity. On SELinux hosts use an appropriate Podman volume label and verify the host security policy; do not globally disable SELinux. Restrict host access and encrypt storage where required. Preserve directory ownership and labels during restore. Never proxy or publicly serve `/uploads/` or the underlying directory: all receipt, invoice and signed-form downloads must continue through Django's authorization checks. Verify direct URLs fail and that owner/committee access and non-owner denial remain correct.

Forward stdout/stderr to the user service journal; configure bounded retention and access controls and integrate with the host's monitoring. Log startup, migrations, errors, restart counts and dependency failures without document contents, bank details, credentials or sensitive query strings. Alert on service down, failed readiness, repeated restarts, storage exhaustion, failed backups and database connectivity. Define retention and review access with the operator; application logging must not rely on the current Wise rotating file.

Implement two small unauthenticated, non-sensitive endpoints, with no redirects and no cache: **liveness** reports that the process can answer without contacting PostgreSQL; **readiness** performs a bounded database query and checks essential runtime configuration/storage availability without writing user data. Return only success/failure, not credentials or dependency details. Permit them through applicable middleware without granting access to other routes. Use a valid configured Host and a trusted scheme: preferably probe through the proxy over HTTPS, or from a controlled local health client with the correct Host and trusted `X-Forwarded-Proto` under the same network restrictions. Restrict exposure at the proxy/firewall, set timeouts and alert thresholds, and avoid restarting a healthy process in a loop solely because PostgreSQL is temporarily unavailable. Make readiness failure remove traffic or show maintenance, not trigger repeated schema operations.

## Release and operating procedure

The future implementation should document exact commands for its installed Podman/Quadlet versions. The following is the required sequence and ownership, not a runnable deployment script:

1. **Prepare:** database and proxy operators provision the database, verified TLS, restricted access and DNS. The application operator provisions the rootless account, lingering, network, private media path, secret files, Quadlet, monitoring and encrypted backup destination. Validate UID mapping, SELinux, secret permissions, hostnames and external service access. Start with a new empty PostgreSQL database or complete the separate migration below.
2. **Build and stage:** build and scan the pinned image, run deployment configuration checks, and retain the previous image and configuration. Confirm the new image contains the collected manifest and that secrets and local data are absent. Test the release against a restored copy before production, especially for destructive migrations.
3. **Quiesce and back up:** place the proxy in maintenance mode, drain in-flight requests and stop the old app; stop all other database and media writers, including scheduled jobs and external clients. Take and verify the coordinated backup described below. Keep the system unavailable until the database and application versions are compatible.
4. **Migrate once:** serialize releases with an operator-held deployment lock covering all deployment paths. Run a one-off management container from the **new image**, as the same mapped identity with the same production settings, secrets, database access and media mount, executing `python manage.py migrate --noinput`. Do not start migrations independently in each web worker or on every restart. On failure keep traffic blocked, inspect the error and decide whether to resume or restore; never start an incompatible image. Create the first administrator through a controlled one-off operation, not demo seeding.
5. **Start and verify:** start the pinned Quadlet, check journal and liveness/readiness through the intended trust path, then exercise login, CSS/static assets and authorized document download before reopening traffic. Confirm database writes, external integration behavior and monitoring. Restart or reboot-test the user service to verify lingering, mount persistence and recovery.
6. **Rollback:** first block traffic and stop writers. The previous image is usable only if the resulting schema and data are backward-compatible; otherwise restore the coordinated pre-release database and media backup and the matching old image/configuration. Restoring discards later changes and cannot undo external payment/email effects: reconcile those with their providers before reopening traffic. Record the release, migration outcome and rollback decision.

## Backup, restore and existing SQLite data

Back up PostgreSQL and uploads as a **coordinated recovery point**. For this single-instance design the simplest consistent method is a maintenance window: drain and stop the app and every other writer to both stores, verify writes have stopped, take a database-consistent backup using the database owner's supported PostgreSQL procedure and copy/snapshot the media volume, then record both artifacts under the same timestamp and release/schema version before resuming writes. A database dump alone is not atomic with a live filesystem copy; without quiescence, use a separately designed and tested coordinated snapshot protocol. Ensure external database administrators agree not to introduce concurrent writers during the window.

Encrypt backups in transit and at rest, restrict access, retain off-host copies under a documented schedule/retention policy, and monitor completion and capacity. Regularly restore both artifacts into an isolated environment with matching image/configuration and appropriately protected test secrets; restore file ownership, UID mapping and SELinux labels. Verify database migrations, row counts, login, sample document references and file checksums, authorization and application readiness before considering a recovery point usable. Record recovery time and acceptable data loss with the service owner. Backups and restored copies contain personal and financial data.

If existing SQLite data must be retained, treat conversion as a separate rehearsed migration, not `migrate` alone:

1. Inventory the SQLite database, media files, schema/migration state and enabled integrations; stop all writers and securely copy both SQLite and uploads for rollback. Rehearse on isolated copies first.
2. Create an empty PostgreSQL target, apply the matching schema and use a tested data-transfer procedure that preserves primary/foreign keys, relationships, password hashes, permissions, content types, audit data and file paths. Handle Django-created rows and PostgreSQL sequences explicitly; do not blindly load a fixture over conflicting post-migration rows.
3. Compare row counts, key relationships and representative records across all apps, reset/verify sequences, check login and permissions, and compare referenced media files and checksums. Test payments and external integrations without triggering real transfers or messages.
4. Schedule a final write freeze, repeat the verified transfer and validation, switch the app to PostgreSQL, and retain the original SQLite/media backup for rollback until acceptance. Do not enable concurrent SQLite and PostgreSQL writers. Reconcile any external side effects before reverting.

## Future artifact inventory and acceptance checklist

Future work must deliver an image definition and build exclusions, build-only settings, production database/TLS and logging validation, probe endpoints, a rootless Quadlet plus secret integration, and version-specific installation/release/backup procedures. These artifacts are not provided here.

Before production, execute and record at least the following:

- [ ] Production startup and management commands reject missing or published secrets, invalid hosts, SQLite and invalid PostgreSQL/TLS configuration; development still works with SQLite.
- [ ] PostgreSQL connectivity succeeds with the correct CA and hostname and fails for an untrusted CA, wrong hostname or disallowed client; dependency failure yields bounded readiness failure, not a restart storm.
- [ ] Only the proxy can reach the app; spoofed forwarding headers from clients are discarded. HTTPS redirects, HSTS, host validation, CSRF and secure cookies behave as intended.
- [ ] Built CSS and manifest-backed static assets load from the image with production settings; the runtime root filesystem is read-only and no production secret appears in image history or build context.
- [ ] Owner and committee can download an authorized document; unauthenticated and unrelated users cannot, and a direct `/uploads/` request never exposes files. Uploads survive service restart and image replacement.
- [ ] Liveness/readiness return the intended status through the production proxy and during a database outage; journal logs and alerts expose failures without leaking sensitive values.
- [ ] A serialized migration, service restart, host reboot, backup, isolated restore and compatible/incompatible rollback have been rehearsed. If SQLite migration is needed, validate the full conversion and file reconciliation separately.

These are proposed acceptance checks; none has been executed as part of this design.