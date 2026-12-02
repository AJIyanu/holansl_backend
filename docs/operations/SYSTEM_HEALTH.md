# System Health

The admin page at `/dashboard/admin/system-health` gets PostgreSQL snapshots from
`GET /account/system-health/` and application summaries from the Sentry Explore
API. It reports 24-hour sampled trace counts, p95 latency, error events and slow
routes for the browser, Next.js server and Django. PostgreSQL metrics are kept
in Redis, including one storage snapshot per UTC day for up to 31 days.

## Access and deployment

Deploy the backend before the admin frontend. The accounts migration defines
`accounts.view_system_health`. Existing grant hooks give the new permission to
CEO and CTO as usual. Access requires active staff status, executive group
membership and the permission, or the active staff bootstrap superuser.
Django's `/account/me/` capability controls page and menu visibility, and the
health API separately authorizes every request. Set
`SYSTEM_HEALTH_BOOTSTRAP_USER_ID` on the backend to the UUID of the account
created by `createsuperuser_if_not_exists`. With the setting empty, the
bootstrap admission path is disabled.

## PostgreSQL collection

Set `SYSTEM_HEALTH_REDIS_URL` in both the Django service and the scheduled job.
Use a Redis instance with private access and enough capacity to retain 31 days
of snapshots. Set `SYSTEM_HEALTH_DATABASE_URL` on the scheduled job to a
PostgreSQL DSN for a dedicated role with access to the database and the relevant
statistics. Prefer a direct or session-mode connection that accepts libpq
startup options and enforce TLS for remote connections. Verify that
`pg_stat_statements` is enabled, its schema is accessible, and the role can see
query IDs from the application connection role. PostgreSQL administrators may
use `pg_read_all_stats` for the latter when their hosting policy permits it.
Query text and parameter values are never selected by the collector.

Run `python manage.py collect_system_health` in a single scheduled job every
15 minutes. Confirm two successful consecutive runs. The latest snapshot shows
instance client connections versus configured maximum, waiting locks scoped to
the current database, and sizes for the 15 largest relations. A snapshot older
than 30 minutes is marked stale. Query rankings compare cumulative counters
from consecutive successful reads. A query needs two observations before its
interval cost can be calculated. Look up its query ID privately in
`pg_stat_statements`. Execute plan analysis against a representative staging
database. Connection counts refer to PostgreSQL server connections. Pooler
client connections require separate provider metrics.

## Sentry setup

The HolanSL Sentry organization slug is `holan-integrated-services-limi` and
its region is `de`. The three projects are already provisioned.

| Component | Project slug | Numeric project ID |
| --- | --- | --- |
| Browser | `holansl-browser` | `4512532637614160` |
| Next.js server | `holansl-next-server` | `4512532637220944` |
| Django | `holansl-django` | `4512532637548624` |

Retrieve each DSN from the project's **Client Keys (DSN)** settings or run
`sentry dsn list holan-integrated-services-limi/<project-slug>`. Configure these
environment variables.

| Service | Settings |
| --- | --- |
| Render web and any Celery worker | `SENTRY_DSN` for Django, `SENTRY_ENVIRONMENT` |
| Vercel browser build | `NEXT_PUBLIC_SENTRY_DSN` for the browser, `NEXT_PUBLIC_SENTRY_ENVIRONMENT` |
| Vercel server | `SENTRY_DSN` for Next.js, `SENTRY_ENVIRONMENT`, `SENTRY_ORG`, `SENTRY_REGION` (`us` or `de`), `SYSTEM_HEALTH_SENTRY_TOKEN` with organization read access |
| Vercel project filter settings | `SYSTEM_HEALTH_SENTRY_BROWSER_PROJECT`, `SYSTEM_HEALTH_SENTRY_NEXT_PROJECT`, `SYSTEM_HEALTH_SENTRY_DJANGO_PROJECT` with the corresponding numeric project IDs |
| Optional Vercel source-map upload | `SENTRY_AUTH_TOKEN` for build-time upload, `SENTRY_SOURCE_MAP_PROJECT` with the browser project slug |

Use the same monitoring environment across projects so Explore queries select
the matching data. The SDKs sample root traces at 20 percent and carry sampling
decisions across instrumented requests. Errors are sent separately. Session
replay is disabled. The app strips request data and exception messages and
preserves spans, timings and safe route names. Django SQL spans retain a hash
of the SDK's SQL description to help identify repeated calls in a trace. This
hash is independent of the PostgreSQL query ID.

## Staging acceptance and alerts

- Confirm CEO and CTO access, access for the configured bootstrap superuser, and
  denial for ordinary staff, another superuser and a signed-out browser. Check
  the Django API directly as well as the admin page.
- Open a procurement list, ledger activity view and generated invoice PDF.
  Inspect a sampled trace for the browser-to-Next.js-to-Django path, SQL
  timing and the PDF render span. Check that exported trace and error samples
  contain no request cookies, credentials, document contents or client details.
- Run those same workflows against representative current and forecast record
  counts. Compare query counts, recurring query cost, execution plans and
  response times. Use the measured baseline to configure Sentry latency and
  error alerts, plus scheduled collector failure and database pressure alerts
  through the deployment and database providers.
