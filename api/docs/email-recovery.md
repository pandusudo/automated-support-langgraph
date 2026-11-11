# Email job retry and recovery

## Guarantees and limits

PostgreSQL is the source of truth. Redis messages are delivery notifications and
may be duplicated or lost. The system provides at-least-once execution with
checkpoint continuation and guarded delivery claims, not exactly-once SMTP.
Worker concurrency remains one; increasing it is phase 5.

Each worker execution takes the same ticket advisory lock as HTTP resume.
An execution token fences database writes and completion updates. A worker reads
checkpoints and claims before starting: completed graphs and interrupts do not
consume attempts, and unresolved delivery claims stop automatic execution.
Worker and webhook-related resume executions request durability="sync": each
checkpoint write finishes before the next graph step. LLM/network calls remain
async. An empty next-step list alone is not accepted as proof of completion; a
terminal graph status is also required.

Human-authorized HTTP resumes also record an execution token and heartbeat, but
do not consume an automatic worker attempt.

Three graph execution attempts are allowed. After existing node/provider retries
finish, transient failures schedule retry through the PostgreSQL outbox after
30 seconds and then 120 seconds. Early duplicate messages cannot bypass that
schedule. No Celery autoretry is layered on top. Authentication, exhausted quota,
validation, and unknown failures stop as failed. SMTP uncertainty always takes
precedence over retry classification. Outbox publication attempts are separate
from graph attempts.

The graph deadline is 500 seconds, Celery soft/hard limits are 540/600 seconds,
and Redis visibility timeout is 900 seconds. These are deliberately ordered.
On cancellation, a running SMTP thread is drained rather than abandoned while
the ticket lock is released. A hard process kill still leaves delivery evidence
for reconciliation. Worker-lost redelivery is enabled; persistent attempt/status
checks prevent an unbounded execution loop.

## Reconciler

Run make reconciler, or start the reconciler Compose service. It checks every
minute, without calling LLMs or SMTP. make recover-once performs one batch.

Candidates are processing events with no heartbeat for 60 seconds and queued
events whose last successful publish is older than 20 minutes. Fresh queued
outbox entries and future retries are left to the dispatcher. A stale heartbeat
never overrides a held ticket lock. Under the lock, checkpoints and delivery
claims are rechecked before completion, review status, retry, or exhaustion is
recorded. Re-publication can duplicate a delayed Redis message; workers must
always enforce identity, status, schedule, and locks.

Heartbeat is recorded every 15 seconds. If recording it fails, graph execution is
cancelled; persistence failures can leave processing state for later recovery.
Infrastructure failures before graph execution do not consume a graph attempt.
They remain visible in worker logs and may be retried when an old queued event is
reconciled. Recovery requires PostgreSQL and the reconciler to be available; a
complete database/storage loss requires backup/PITR, outside this feature.

## Operator commands

Run commands from api/ against the intended database. EVENT_ID means the public
webhook event_id, not the internal UUID in Celery messages. Notes should contain
short operational evidence, never secrets or email content.

```bash
uv run --locked python -m jobs.recovery inspect EVENT_ID
uv run --locked python -m jobs.recovery recover --once
```

Inspect shows IDs, status, attempt count, last error type, heartbeat, next retry
time, and delivery keys/statuses. It never prints sender, subject, body, or DSNs.

For a failed event after fixing its cause:

```bash
uv run --locked python -m jobs.recovery retry EVENT_ID --note "Corrected service configuration"
```

If its three-attempt budget was exhausted, an operator must explicitly authorize
a fresh budget:

```bash
uv run --locked python -m jobs.recovery retry EVENT_ID --reset-attempts --note "Reviewed failure and corrected configuration"
```

Retry refuses unresolved claims and active jobs. If the checkpoint is already
finished or waiting for review, it records that state without scheduling graph
execution. Manual retries and delivery decisions are recorded in
email_recovery_action. Reconciliation itself never publishes or sends email.

For needs_reconciliation, first check MailHog/provider records. If delivery was
confirmed, record sent so continuation skips SMTP:

```bash
uv run --locked python -m jobs.recovery reconcile EVENT_ID --delivery-key DELIVERY_KEY --decision sent --note "Confirmed delivery in provider records"
```

Only if non-delivery is verified, authorize a future claim by recording not-sent:

```bash
uv run --locked python -m jobs.recovery reconcile EVENT_ID --delivery-key DELIVERY_KEY --decision not-sent --note "Verified no delivery occurred"
```

Then use retry separately. A not-sent decision permits a later send, so it must
not be guessed from a missing acknowledgement or an incomplete mailbox search.
If the outcome is still unknown, leave the claim unresolved. Never delete claims
or manually overwrite their statuses to bypass this procedure.

For Docker, run these commands in a one-off worker container, for example:

```bash
docker compose -f ../docker-compose.yml run --rm --no-deps worker python -m jobs.recovery inspect EVENT_ID
```

The worker image must be rebuilt after code/migration changes. Do not point a
host command at a different PostgreSQL instance than the containers use.

## Upgrade and manual verification

1. Stop worker, dispatcher, and reconciler gracefully. Do not delete any volumes.
2. Take a PostgreSQL backup and verify it can be read.
3. Rebuild the API/worker/dispatcher/reconciler images. Run make migrate against
   the correct database, or run python -m config.migrations upgrade in a one-off
   rebuilt worker container. Startup never applies migrations.
4. Start the API, dispatcher, worker, and reconciler after migration completes.
   Revision 0003_email_recovery adds attempt/liveness fields and an audit table;
   it preserves event bodies, status, identities, and existing delivery records.
5. Submit a new webhook and inspect it. It should finish or reach human review.
6. For a reproducible transient fault, use the test harness below: observe queued
   retries at 30/120 seconds and failed after the third attempt. Actual LLM results
   are not deterministic fault injection.
7. Check a known SMTP uncertainty using inspect; verify retry is refused until
   an explicit sent/not-sent decision is recorded. Then retry and check MailHog.

A graceful stop is not a crash test. Never kill a real worker or clear its Redis
queue just to test recovery. Use disposable test infrastructure.

## Isolated fault-injection harness

Enable pgvector in public on a disposable PostgreSQL database. Use a dedicated
Redis test database and unique queues; no actual OpenAI or SMTP calls are made.

```bash
TEST_DATABASE_URL=postgresql://USER:PASSWORD@localhost:15432/TEST_DB \
TEST_REDIS_URL=redis://localhost:6380/14 \
RUN_CELERY_INTEGRATION=1 \
uv run --locked pytest -q tests/integration/test_worker_crash_recovery.py
```

The test-only recovery_worker_fixture kills a prefork child once inside a graph
node, kills it after a simulated SMTP acceptance, and simulates loss of a message
from a unique queue. Assertions check continuation, bounded attempts, manual
reconciliation, audit records, and absence of a second fake SMTP acceptance.

Additional tests cover stale heartbeat with an active advisory lock, token
fencing, atomic retry/outbox updates, manual reset, cancellation, and migration
from populated older tables. No fault-injection flags are exposed in production
settings or HTTP endpoints.
