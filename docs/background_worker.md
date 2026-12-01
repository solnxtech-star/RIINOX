# Background worker: one switch

RIINOX has one setting for all background work:

```
BACKGROUND_WORKER_ENABLED=false   # default: no Celery worker
BACKGROUND_WORKER_ENABLED=true    # a Celery worker (with the scheduler inside it) runs
```

Code never checks this itself: it calls `core.helper.background.run_in_background(task, ...)`, which
queues the task for the worker, or runs it in the web process right after the database commit.

## What the switch changes

| Work | `false` (no worker) | `true` (worker) |
|---|---|---|
| Notification emails | Sent from the web process on a small thread pool; lost if the server restarts mid-send | Queued; retried with backoff |
| Search-by-photo indexing of new photos | Indexed once after the upload commits; a failure is caught up by `manage.py build_image_index` | Queued; retried |
| Product imports | Imported in the request (500 rows max) | Queued (5,000 rows max); notification when done |
| Import photos | Fetched in batches the import page asks for | Fetched in the background; notification when done |
| Scheduled jobs (billing renewals, period ends, expiries, reconciliation, webhook backlog, expiring-batch and overdue-invoice alerts, cart clean-up, photo index catch-up) | **Do not run** | Run by the scheduler (beat) inside the worker |

Settings that follow the switch (you don't set them; setting them overrides it):

- `CELERY_TASK_ALWAYS_EAGER` = `not BACKGROUND_WORKER_ENABLED`
- `NOTIFICATION_EMAIL_MODE` = `celery` when on, `thread` when off

A half-done switch shows a warning at every start (`manage.py check`): `riinox.W001`–`W004`.

## Turning it on (Render)

1. **Redis that keeps its data.** Queued jobs and sign-in sessions live in Redis. Use a paid tier with
   persistence and the `noeviction` policy before turning the worker on.
2. **Create the worker service**: *New > Background Worker*, same repo and Dockerfile as the web service,
   start command `/start-celeryworker`, same environment variables as the web service.
3. **Start the worker first**, then set `BACKGROUND_WORKER_ENABLED=true` on **both** the web service and the
   worker, and **delete** `CELERY_TASK_ALWAYS_EAGER` and `NOTIFICATION_EMAIL_MODE` if they are set.
4. Deploy. Check the worker log shows `celery@... ready` and `beat: Starting...`, and the web log has no
   `riinox.W00x` warnings.

The worker listens on two queues: `celery` (emails, indexing, scheduled jobs) and `imports` (product imports
and their photos).

## The scheduler (beat): exactly one

Beat runs **inside** the worker (`CELERY_EMBED_BEAT=true`, the default), so one service does everything.
Beat must run exactly once, or scheduled jobs such as billing renewals would run twice. When you add a
second worker:

1. Set `CELERY_EMBED_BEAT=false` on every worker.
2. Add one more service with start command `/start-celerybeat`.

## Scaling later

- More workers: add worker services (with `CELERY_EMBED_BEAT=false`, see above).
- Separate queues: `CELERY_WORKER_QUEUES=imports` on dedicated import workers, `CELERY_WORKER_QUEUES=celery`
  on the others, so a big import never slows emails.
- Bigger imports: `PRODUCT_IMPORT_MAX_ROWS_BACKGROUND`, `PRODUCT_IMPORT_MAX_FILE_MB`.

## Turning it off

1. Set `BACKGROUND_WORKER_ENABLED=false` on the web service and deploy.
2. Finish anything still queued: `python manage.py run_pending_jobs` (safe to run twice; `--dry-run` to count).
   Photos waiting for the worker are also fetched by the import page again automatically.
3. Remove the worker service.
