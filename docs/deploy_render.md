# Deploying RIINOX on Render

## Every deploy

1. **Back up the database** before deploys that contain migrations.
2. Push. Render builds the image and runs the migrations (see below), then starts the new servers.

## Migrations: the pre-deploy step (recommended)

Running `migrate` while each server starts means two servers starting together can race, and a failed
migration leaves a half-started server. Render's **Pre-Deploy Command** runs once per deploy, before any new
server starts, and a failure stops the deploy cleanly. (Pre-deploy commands need a paid Render instance.)

1. Web service → **Settings → Pre-Deploy Command**: `python manage.py migrate --noinput`
2. Web service → **Environment**: `RUN_MIGRATIONS_ON_START=false`
3. Deploy. The log shows "Migrations run in the pre-deploy step".

Until both are set, migrations keep running at server start (the default), so nothing breaks in between.
Background workers never run migrations.

## One-off steps for the December 2026 release

Run each once, after the deploy, from the web service's **Shell** (outside any request):

| Command | What it does |
|---|---|
| `python manage.py backfill_file_sizes` | Stores the size of every file uploaded before sizes were recorded (asks Cloudinary once per old file), then recounts each shop's storage. Safe to re-run; `--dry-run` to count first. |
| `python manage.py reconcile_usage` | Recounts this month's transactions per shop from the Transaction table. Runs hourly by itself once the background worker is on. |
| `python manage.py build_image_index` | (If not done before) photo-search vectors for existing product photos. |

What the release changes in the database (all applied by `migrate`):

- Receipt numbers come from a PostgreSQL sequence per year, continuing from the old counter.
- Transaction IDs are unique per organization; purchase order numbers are a series per organization.
- New indexes, including trigram search indexes (`pg_trgm` extension, created by the migration) and a BRIN index
  on the audit log.
- File size columns on uploaded-file tables.

## Environment variables (all optional; defaults shown)

| Variable | Default | Notes |
|---|---|---|
| `BACKGROUND_WORKER_ENABLED` | `false` | See docs/background_worker.md |
| `DB_POOL_ENABLED` / `DB_POOL_MAX_SIZE` | `true` / `10` | Keep web processes × max size (+ the worker) under the database's connection limit |
| `WEB_CONCURRENCY` | `1` | Server processes: 1 on 512 MB, 2–4 on 1–2 GB |
| `RUN_MIGRATIONS_ON_START` | `true` | `false` once the pre-deploy command is set |
| `NOTIFICATION_READ_RETENTION_DAYS` | `90` | Read notifications are deleted this long after being read |
| `AUDIT_LOG_RETENTION_YEARS` | `7` | Audit entries older than this are deleted (the purge is itself audited) |
| `REDIS_TIMEOUT_SECONDS` / `REDIS_MAX_CONNECTIONS` | `2` / `50` | |

## Scheduled jobs (need the background worker)

Billing renewals, period ends, expiries, reconciliation, webhook backlog, usage recount (hourly), expiring-batch
and overdue-invoice alerts, cart clean-up, photo index catch-up, and the daily retention purges. Without the
worker they don't run; `python manage.py purge_expired_records` and `reconcile_usage` can be run by hand.

## Later: Redis

Sign-in sessions and queued jobs live in Redis. Before turning the background worker on (or as usage grows),
move to a paid Redis with persistence and the `noeviction` policy.
