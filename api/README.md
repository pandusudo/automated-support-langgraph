# CampaignGuard API

CampaignGuard keeps one graph and one checkpoint thread per ticket. The API creates the
UUID once, and the graph requires `ticket_id == thread_id`. Build graphs with
`build_graph(checkpointer, ticket_repository=None, sender=None)`; the FastAPI lifespan owns
PostgresSaver and explicitly opens/closes its pool. No graph is compiled on import.

## Configuration

Required: `DATABASE_URL`. LLM access uses `OPENAI_API_KEY`.
Embeddings for document uploads and retrieval use OpenAI `text-embedding-3-small`.
The unused `HUGGINGFACE_API_KEY` and `EMBEDDING_MODEL` settings have been removed;
old entries in local `.env` files are ignored and may be deleted.
`ADMIN_DRAFT_MODEL` has no default: configure a stronger model for AI-assisted admin
drafting. Manual composition and closing remain available without it.
`POSTGRES_POOLER_ENABLED=false` by default; enable it to disable prepared statements
when using a connection pooler. `MAX_REGENERATE=2` is separate from CRAG retries.

SMTP uses `SMTP_HOST`, `SMTP_PORT=587`, `SMTP_FROM`, `SMTP_USERNAME`,
`SMTP_PASSWORD`, and `SMTP_STARTTLS=true`. Missing host/from fails explicitly.
Tests inject a mock sender and never send real emails.

For existing unversioned installations, apply applicable legacy SQL once, then
validate adoption with the Alembic tooling. New databases use `make migrate` and require
pgvector, as before. New tables: `delivery`, `ticketoutcome`. The existing ticket
table gains the external UUID, email, status, and handoff reason. Existing integer
primary keys are retained. Existing pending checkpoints use the old interrupt
contract and are not migrated; drain them before upgrading.

## Review API

`POST /tickets` accepts `content` and `email`, returning `thread_id`.
`GET /tickets/{ticket_id}/pending` returns `kind`, `payload`, and `thread_id`.
Resume on the same thread with `POST /tickets/{ticket_id}/resume`:

```json
{"interrupt_id":"<id-from-pending>","kind":"review","review":{"decision":"approve"}}
```

Other decisions: `edit` with nonempty `edited_body`, `regenerate` with nonempty
`reviewer_notes`, or `reject`. Approval without a draft is invalid. Invalid input
returns 422, unknown ticket 404, and no pending interrupt or kind mismatch 409.
The supported kinds are `review`, `admin_compose`, and `admin_review`. Unknown
kinds fail schema validation (422); a valid kind mismatching the pending interrupt
returns 409.
The legacy `/tickets/{ticket_id}/review` endpoint is deprecated and returns 410;
use `/resume` with the current interrupt ID instead.

Regenerated drafts always return to review. A third regeneration request with
the default limit, or rejection, sets `needs manual handling` and pauses at
`admin_compose`. No outcome is finalized until the admin sends or closes.
Out-of-scope results still finalize without sending.

### Admin composition

Use the same resume endpoint and ticket ID. Write the complete body directly:

```json
{"interrupt_id":"<id-from-pending>","kind":"admin_compose","compose":{"mode":"manual","body":"Your handwritten reply."}}
```

Or request a draft from an instruction:

```json
{"interrupt_id":"<id-from-pending>","kind":"admin_compose","compose":{"mode":"ai","instruction":"Explain that the refund period has expired."}}
```

This calls the configured admin model, then pauses at `admin_review`; drafts are
never sent automatically. The pending payload contains `ai_draft`, the latest
instruction, instruction history, and `revision_count` (initially zero).

```json
{"interrupt_id":"<id-from-pending>","kind":"admin_review","review":{"action":"approve"}}
{"interrupt_id":"<id-from-pending>","kind":"admin_review","review":{"action":"edit","body":"An edited final reply."}}
{"interrupt_id":"<id-from-pending>","kind":"admin_review","review":{"action":"revise","instruction":"Make it shorter."}}
```

Revisions include earlier admin instructions and the previous AI draft; each
revision increments the counter and returns to review. There is no revision cap.
Ticket/customer text and optional retrieved docs are untrusted background, kept
separate from admin instructions. Missing facts are represented as
`{{TODO: short description}}`; names are not guessed from email addresses.
The current ticket schema has only raw text and email, so no separate conversation
history or customer-name integration is added.

To close without replying at compose:

```json
{"interrupt_id":"<id-from-pending>","kind":"admin_compose","compose":{"mode":"close","reason":"Duplicate request."}}
```

Manual and AI-assisted sends both record `manual_sent`; `sent_by` is respectively
`admin_manual` or `admin_ai`. Closing records `closed_no_reply`, status `closed`,
and the reason. Empty bodies and TODO placeholders are rejected with 422 before
resuming a send, leaving the interrupt available for correction. Missing admin
model configuration returns 503 before AI composition/revision resumes; manual
and close do not require a model.

The review decision still supports writing an entire reply using `edit`.
All resumes now require interrupt_id; the legacy review endpoint returns 410. Tickets already finalized as manual handoff
under Phase 1 are not automatically reopened by this release.

Deliveries use an atomic unique claim keyed by ticket UUID and SHA256(body).
Successful deliveries are skipped on replay. SMTP cannot participate in the DB
transaction: crashes or errors after claiming leave a delivery requiring manual
reconciliation. Such claims are never automatically resent or marked successful.
Inspect the delivery record and SMTP provider logs before operational recovery.
The sender rejects empty bodies and unresolved `{{TODO: ...}}` placeholders.
Resume requests use a per-ticket PostgreSQL advisory lock; direct graph callers
must provide equivalent serialization.

Outcomes record sender, decision, original draft, final body, regeneration count,
review wait seconds, handoff reason, and draft/final SequenceMatcher ratio (null
when unavailable). `regenerated_then_sent` takes precedence over approved/edited
on the reviewer path; admin sends use `manual_sent`. Admin outcomes additionally
record mode, latest instruction and instruction history, latest AI draft, revision
count, close reason, and `ai_draft_similarity` against the final body. These fields
use the existing JSON outcome column, so the earlier admin-composition milestone needed no additional migration.

## Development

Run these commands from the `api` directory:

```sh
make help        # List all commands
make install     # Install locked dependencies and development tools
make db          # Start PostgreSQL using the existing Compose file
make run         # Start the local API with auto-reload on port 8000
make build       # Build the production API Docker image
make test        # Run the test suite
make check       # Run lint, formatting checks, mypy, and tests
```

Local startup needs `DATABASE_URL` in the environment or `api/.env`, pointing to
PostgreSQL (use `localhost:5432` when using `make db`). If creating a new `.env`,
copy `.env.example` first. If `.env` already exists, add only missing settings;
do not overwrite existing credentials. With the default Compose credentials:

```dotenv
DATABASE_URL=postgresql://postgres:postgres@localhost:5432/support_tickets
```

Compose supplies this URL to its API container automatically; a locally launched
API needs it separately. Adjust the URL when database credentials differ.
Credentials use Pydantic `SecretStr` and are unwrapped only at service boundaries.
Configuration validation hides input values, and startup errors list invalid
setting names without the raw validation input. Make's run/serve targets use
standard tracebacks without local-variable dumps. Do not log secret values or
raw validation error dictionaries. Previously exposed credentials should be
rotated if they appeared in shared logs or screenshots.

 Existing databases still
need the migration described above; only `make migrate` applies migrations.
Use `make run PORT=8001` to change the port, or
`make test PYTEST_ARGS='-q tests/test_admin.py'` to select tests.
`make serve` runs without auto-reload. `make up` starts the full Compose stack,
including the frontend; `make logs` follows API logs and `make down` stops the
stack without removing database volumes. `make build IMAGE=my-api:local` changes
the production image tag. Docker commands require Docker with Compose installed.

The equivalent direct commands are:

```sh
uv sync --group dev
uv run pytest -q
uv run ruff check src tests
uv run mypy src
```

Set `TEST_DATABASE_URL` to run the opt-in PostgreSQL migration/delivery/persistence
test. It creates and drops an isolated schema. Other tests use MemorySaver,
fake models, a fake ticket repository, and mock senders.

The compiled graph export is [docs/graph.mmd](docs/graph.mmd).

## Document ingestion

Apply `migrations/002_document_ingestion.sql` to existing document tables before
starting this release. Back up the database first. Legacy rows retain their IDs
and remain searchable; they are marked `legacy_chunk` because their complete
original source cannot be recovered. Upload the original files again when needed.

New uploads store one parent document with complete extracted body text and many
ordered embedding chunks. Original files are not retained. DOCX body paragraphs
and tables are supported; headers, footers, footnotes, text boxes, and text inside
images are not guaranteed. PDF extraction preserves page breaks but cannot
reliably reconstruct table layout. Pages without text generate warnings; fully
empty documents are rejected. OCR is not included.

Chunking respects paragraph boundaries where possible, uses a 512-token ceiling,
and overlaps up to 64 tokens without crossing a paragraph boundary. This is
structure-aware chunking, not semantic chunking. Uploads are limited to 10 MiB.
Embedding batches are validated before a single database transaction publishes
the parent and all chunks.

`GET /documents` lists metadata; `GET /documents/{id}` returns extracted text;
`GET /documents/{id}/chunks` returns ordered chunks without vectors. Listing
supports `offset` and `limit` (maximum 100). Upload returns parent `document_id`,
title, chunk count, extraction metadata, and warnings.
Chunk token limits can be configured with `CHUNK_MAX_TOKENS` and
`CHUNK_OVERLAP_TOKENS` (defaults 512/64, overlap must be smaller than maximum).
PDF page ranges are recorded in metadata and included in retrieved references.

## Business scope

Configure `COMPANY_NAME`, `COMPANY_DESCRIPTION`, and JSON-list `SUPPORT_TOPICS`
through the environment. Defaults retain GiveKind. The business profile determines
scope; uploaded documents supply answers and policy details. A prohibited request
can still be in-scope, and absent knowledge does not imply out-of-scope.

Assessment returns `scope_decision` (in_scope/out_of_scope/uncertain), short reason,
and reason code. Uncertain tickets pause before retrieval at `kind=scope_review`:

```json
{"interrupt_id":"<id-from-pending>","kind":"scope_review","review":{"decision":"in_scope","reason":"Related to our payout service."}}
```

Use `out_of_scope` to finish without sending. Confirming in-scope resumes the normal
retrieval/risk-gate flow and may auto-send; it is not draft approval. The original
assessment and operator decision are recorded separately. Existing boolean-only
checkpoints retain routing; missing scope routes to confirmation rather than
rejection. No database migration is needed for these checkpoint/outcome JSON fields.

## Prompt contracts

Relevance, query rewrite, and email generation prompts live in `graph/prompts.py`.
Empty retrieval returns relevance 0 without scoring with an LLM. Relevance is an
answer-coverage score, not a calibrated confidence probability; the existing
threshold 50 and urgency threshold 80 are unchanged and await evaluation.
Rewrite outputs must be nonempty text and distinct from attempted queries;
invalid outputs raise validation errors rather than silently repeating retrieval.
Generated email bodies must be nonempty text, use the customer's language, and
avoid unsupported facts or promises. TODO placeholders remain blocked by the
sender. Prompt improvements alone do not guarantee grounding or injection safety.

## Interrupt identity and recovery

Every pending response includes `interrupt_id`. All POST resume bodies MUST echo
that ID alongside `kind`; missing IDs return 422 and stale IDs/kinds return 409.
Resume uses LangGraph's ID-addressed resume mapping under the per-ticket lock.
The old `/tickets/{id}/review` endpoint now returns 410 Gone; use pending/resume.
Earlier examples above require adding `interrupt_id` from the current pending
response. Fetch a new pending response after every regeneration or AI revision.

Invalid automatic drafts route to review before sending, including empty/non-text
outputs and TODO placeholders. Invalid rewrites immediately route to review without
repeating retrieval; one rewrite attempt is counted and the last knowledge retained.
Provider failures remain errors governed by transient retry policy. Urgency now has
explicit severity bands; relevance and urgency thresholds remain unchanged and
are not empirically calibrated.

### HTTP response contracts

Successful responses keep their existing object/list shape without a global
response envelope. Public response models live in `src/schemas/` and
are exposed in OpenAPI. Document responses exclude database relationships and
embedding vectors. Ticket create/resume responses retain dynamic graph fields;
pending-review responses have a fixed schema.

Errors keep FastAPI's `{"detail": ...}` contract: expected HTTP errors preserve
their status and headers, and request validation returns 422 with a detail list.
`src/errors.py` registers application-wide handlers. Unexpected exceptions return
500 with `{"detail": "Internal server error"}` and log the traceback on the server.
Document ingestion failures also log their original exception before returning
the existing public error message. Avoid including sensitive values in exception
messages; server logs may contain exception details.

Python code organization:

- `src/routers/`: HTTP endpoints, request parsing, dependencies, response schemas.
- `src/services/`: business workflows called by routers. `documents.py` orchestrates
  ingestion and persistence; `tickets.py` orchestrates creation, pending review,
  and resume. `errors.py` defines transport-independent application failures.
- `src/utils/`: reusable capabilities: document extraction/chunking/embedding
  in `ingestion.py` and email delivery in `delivery.py`.
- `src/repositories/`: database queries and persistence. `documents.py` owns
  document transactions and knowledge search; `tickets.py` owns ticket storage,
  delivery claims, outcomes, and locking.
- `src/models/`: SQLModel database tables and their shared bases. `outcomes.py`
  stores delivery tracking and ticket outcomes in the database.
- `src/schemas/`: HTTP request/response contracts, grouped by feature.
- `src/graph/`: workflow nodes, state, decisions, and structured LLM outputs.
  Resume decisions are shared with the HTTP boundary to keep validation aligned.

The request flow is `routers -> services -> utils/repositories/graph`.
Service operations accept values and streams rather than FastAPI requests
or uploads. HTTP handlers in `src/errors.py` map application failures to the
existing status/detail contract.

Routers serve the HTTP controller role. Services orchestrate feature-specific
business workflows; utilities handle reusable operations without ticket/document
workflow knowledge. `services/errors.py` defines `ApplicationError` and the
business failure kinds, while `src/errors.py` translates them into HTTP responses.

Repositories use named classes: `TicketRepository` and `DocumentRepository`.
`DocumentRepository(session)` borrows the request session; standalone operations
such as graph knowledge search use `DocumentRepository()` with a short-lived
session per operation. `TicketRepository(session)` follows the same borrowing behavior; without a
supplied session it opens short-lived sessions per operation. Write methods keep
their existing commit/rollback behavior, including when borrowing a session.
Ticket locks use a separate transaction so commits during resume do not release
the lock early. Neither repository closes a supplied session. LangGraph
checkpoints remain separate and are persisted by `PostgresSaver`.

Workflow modules live in `src/graph/nodes/`, grouped by stage: assessment,
retrieval, drafting, review checkpoints, handling, admin, and scope. Shared state
and decision types live in `src/graph/contracts/`. The graph builder and prompts
remain in `src/graph/graph.py` and `src/graph/prompts.py`. HTTP ticket dependencies
are provided by routers/dependencies.py. build_graph accepts an optional
document_repository for retrieval, as well as ticket_repository and sender.

### Structure and configuration consistency

Automatic workflow models are configured with ASSESSMENT_MODEL, RELEVANCE_MODEL,
REWRITE_MODEL, and DRAFT_MODEL (all default to gpt-4o-mini). ADMIN_DRAFT_MODEL
retains its explicit opt-in behavior. Embedding model/dimensions are fixed in
src/config/embedding.py; changing embedding space requires a separate data
migration/rebuild.

Resume HTTP wrappers live in src/schemas/tickets.py; shared decision types remain
in src/graph/contracts/review.py. Ticket responses document common lifecycle
fields and retain additional graph fields for compatibility. Absent optional
fields are not inserted into responses.

The supported entrypoint is src/main.py. GET / returns {"status": "ok"};
the starter /items/{item_id} endpoint and unused root CLI scaffold were removed.
Tests are grouped under tests/unit (including HTTP and in-memory workflow tests)
and tests/integration (opt-in PostgreSQL tests). Shared fixtures/helpers remain
in tests/. See migrations/README.md for the one-time legacy upgrade sequence.
Both Docker images install from uv.lock using --locked.

### Async ticket processing

The API uses async graph invocation and PostgreSQL checkpoint persistence.
Create/resume still wait for the graph response; no background worker or webhook
queue is introduced by this change. Independent tickets can overlap while the
workflow within a ticket retains its existing order. Concurrent resume attempts
for one ticket return 409 when its database lock is held.

Graph repositories use SQLAlchemy's async psycopg transport with run_sync to
reuse transaction logic. This bridge is not a thread executor: database I/O uses
the async driver. Document upload remains synchronous. SMTP executes in the
bounded default thread executor and keeps the durable delivery-claim checks.
An uncertain SMTP outcome must still be reconciled before retrying.

Manual checks with Postman and MailHog:

1. Start PostgreSQL, apply pending migrations with make migrate, and start the API.
2. Configure OPENAI_API_KEY and local MailHog SMTP values in .env.
3. POST /tickets with content and email; the response still waits for processing.
4. For pending review, GET /tickets/{thread_id}/pending, then POST
   /tickets/{thread_id}/resume with the returned kind and interrupt_id and a valid
   decision. Approved delivery should appear in MailHog.
5. Send requests for different tickets concurrently; each retains its own state.
   Send two resumes for the same interrupt; only one may advance/send and the
   other returns 409. Reusing a stale interrupt also returns 409.

The synchronous graph mode remains available for offline tools and regression
fixtures. API startup explicitly selects the async mode and async repositories.

### Phase 2: durable email webhook and Redis outbox

The generic webhook accepts email from a trusted adapter. It does not execute the
LangGraph workflow yet. There is no email worker in this phase; events remain
queued even after their message reaches Redis. Do not start a Celery worker
until the processing task is implemented in phase 3.

Set EMAIL_WEBHOOK_TOKEN in api/.env to a long random value. Blank configuration
disables these endpoints with 503. Both endpoints require Authorization: Bearer
followed by that token. Use HTTPS outside local development. The adapter must
forward only inbound messages and avoid feeding application replies back in.

POST /webhooks/email accepts:

```json
{
  "event_id": "manual-email-001",
  "sender": "customer@example.com",
  "subject": "Account access",
  "body": "I cannot access my account."
}
```

The response is 202 with event_id, ticket_id, status=queued and status_url.
GET the status_url with the same authorization header to inspect progress.
The URL is relative to the API. Each event reserves a ticket_id; the ticket row
and graph are created by the future worker, not by the webhook.

Event IDs are 1–200 ASCII letters, digits, dots, underscores, colons or hyphens,
starting with a letter or digit. Body must contain non-whitespace text; subject
may be empty and is limited to 1000 characters. Unknown JSON fields are rejected.
Requests are limited to 1 MiB, including chunked requests. Repeating a validated
payload returns the same identity without another outbox entry; changing its
payload while reusing the ID returns 409. Other errors: 401 invalid authorization,
404 unknown event, 413 oversized body, 422 invalid JSON/schema. No body email,
credential, payload hash, or internal exception is returned by the status API.

Storage and publication are intentionally separate:

1. PostgreSQL commits the email event and outbox entry in one transaction.
2. The API returns 202. Redis being unavailable does not prevent acceptance.
3. The dispatcher claims a 30-second lease, publishes the event's internal ID
   to the inbound_email queue, then records publication in PostgreSQL.
4. Failed publication becomes eligible again after 30 seconds. An abandoned
   lease becomes eligible after expiration. A batch publishes at most 20 entries.

Run make dispatch-once (or python -m jobs.dispatcher --once --limit 20) after
starting Redis. Run it again after the retry delay if Redis was unavailable.
This is a one-shot publisher, not a worker or an automatic polling daemon.
The task name reserved for phase 3 is jobs.process_email; JSON kwargs contain only
the internal event ID. A fixed task ID aids tracing but does not deduplicate
Celery execution. A crash after publish and before recording success may publish
twice; phase 3 must enforce per-ticket locking and checkpoint-based recovery.

Local Redis setup from the repository root:

```bash
docker compose up -d redis
```

Redis is exposed at localhost:6380 by default because 6379 may already be used.
Override REDIS_PORT in the Compose environment if needed, and match the port in
CELERY_BROKER_URL for host-run commands. API containers use redis://redis:6379/0.
API startup does not depend on Redis availability. Redis uses a named volume,
AOF every second and noeviction; this is not a zero-data-loss guarantee.

Apply the additive 0002_email_outbox revision with make migrate before starting
the updated API. The migration adds tables and indexes without modifying existing
application rows. The runtime schema check now expects this revision. Docker dev
images include Alembic files; rebuild the image after dependency changes.
If your local DATABASE_URL targets a different PostgreSQL installation than the
Compose database, correct the connection target before running migrations.

Manual test checklist (Postman):

- Stop Redis; submit an event and verify 202 and queued status.
- Repeat the same request; ticket_id stays the same. Change body with the same
  event_id; expect 409. Without authorization expect 401.
- Restart API; GET status still returns the persisted event.
- Start Redis and run make dispatch-once; expect Published: 1; failed: 0.
- Inspect the dedicated queue using docker compose exec redis redis-cli LLEN
  inbound_email. The event still reports queued, and MailHog remains unchanged.
- Repeat dispatch-once; it must not publish the completed outbox entry again.

Integration tests use TEST_DATABASE_URL and temporary schemas. PostgreSQL must
have pgvector installed in public before running the suite. Optional real Redis
publication tests use TEST_REDIS_URL and uniquely named disposable queues.

For a Docker-run API, rebuild its image after installing Celery. From api/:

```bash
docker compose -f ../docker-compose.yml build api
docker compose -f ../docker-compose.yml up -d --no-deps api
docker compose -f ../docker-compose.yml run --rm --no-deps api python -m jobs.dispatcher --once
```

The last command uses the container DATABASE_URL and Redis service address.
It publishes messages only; it does not start an email-processing worker.

### Phase 3: serial email worker

Phase 3 now registers jobs.process_email and adds continuous dispatcher and worker
services. The phase 2 instructions about having no worker apply only when the
worker is stopped. A running worker consumes the existing inbound_email backlog.
No new database migration is required beyond 0002_email_outbox.

The Celery worker uses prefork with concurrency=1 and prefetch=1. Each task creates
its own asyncio event loop, database engine and checkpoint pool, closes them,
and returns. They are never inherited from the API or reused across closed loops.
The API remains responsive because graph execution occurs in a separate process.

A worker uses the same PostgreSQL ticket lock as the resume API. It starts with
the reserved ticket_id, includes subject and body in the ticket content, and
checks checkpoints before invoking the graph. Existing interrupts become
pending_review; finished graphs become completed without being invoked again.
Failed graph checkpoints are continued with input None, not the original input.
Human review releases the Celery slot; use the existing pending/resume endpoints.
Successful resumes update the corresponding email event status. Terminal graph
failures become failed; uncertain delivery claims become needs_reconciliation.
Completed/failed/reconciliation events are not automatically restarted by a
duplicate message. Automatic failure recovery and retry tooling remain phase 4.
A busy ticket is deferred briefly using bounded Celery retry, rather than running
another graph concurrently. Celery uses late acknowledgements; this alone does
not guarantee recovery from killed processes or exactly-once delivery.

Commands from api/ for a host-run setup with working DATABASE_URL, broker, and SMTP:

```bash
make dispatcher
make worker
```

The dispatcher polls every two seconds, publishes in short batches, and handles
SIGTERM/SIGINT between batches. Worker SIGTERM requests warm shutdown. Avoid
force-killing it; recovery from abrupt shutdown is completed in phase 4.

For Docker, first set EMAIL_WEBHOOK_TOKEN, OPENAI_API_KEY and SMTP values in
api/.env. SMTP_HOST must be reachable from the worker container; localhost refers
to that container, not your host or another MailHog container. Use a test inbox.
Rebuild and start the new services from api/:

```bash
docker compose -f ../docker-compose.yml build api dispatcher worker
docker compose -f ../docker-compose.yml up -d redis
docker compose -f ../docker-compose.yml up -d --no-deps api dispatcher worker
docker compose -f ../docker-compose.yml logs -f dispatcher worker
```

The PostgreSQL container must already be healthy with the phase 2 migration.
These commands avoid recreating the existing database service.

Manual phase 3 checks:

1. Stop worker and dispatcher using docker compose stop worker dispatcher, then
   POST a new authenticated email webhook. Expect 202 and queued status.
2. Start dispatcher and worker. Poll the returned status_url. Expect processing,
   then pending_review, completed, or a visible failed/reconciliation status.
   Processing can be too brief to observe between polls.
3. For pending_review, GET /tickets/{ticket_id}/pending, then POST
   /tickets/{ticket_id}/resume using its current kind and interrupt_id.
   A normal draft review approval uses review.decision=approve; the other
   interrupt kinds use their documented decision schemas. Status should become
   completed or pending_review again if another human step is required.
4. Enqueue another email while the first waits for review. The next email must
   progress without waiting for a human decision on the first.
5. Restart only api while worker is processing; the worker is a separate service
   and continues. Recheck status after API is ready again.
6. Repeat the original webhook payload. It returns the same identity and does not
   enqueue another job. Successful delivery appears in MailHog, never a real inbox
   when configured for testing.

Live model classifications are not deterministic test fixtures: a ticket can
finish out-of-scope, pause for scope review, pause for draft review, or auto-send.
A webhook acceptance response does not promise any particular classification.
For deterministic CI, tests/worker_fixture.py replaces LLM and SMTP calls while
using a real Celery prefork worker, Redis, and PostgreSQL checkpoints. Enable
RUN_CELERY_INTEGRATION=1 with isolated TEST_DATABASE_URL and TEST_REDIS_URL.

### Diagnosing worker graph failures

Follow worker output with docker compose logs -f --tail=200 worker (use
-f ../docker-compose.yml when running from api/). Restart the worker after source
changes; Celery does not reload task code automatically.

Email graph failed records include the internal event_id, ticket_id, status,
error_type, cause_types, and application source locations. When available, they
also include the LangGraph node, upstream HTTP status, allowlisted provider error
code, SMTP reply code, OS errno, or PostgreSQL SQLSTATE. For example,
AuthenticationError with status_code=401 points to upstream API authentication;
SMTP code 535 indicates SMTP authentication rejection; SQLSTATE 28P01 indicates
PostgreSQL password authentication failure. Follow the reported source location
and check the corresponding service configuration.

These diagnostics deliberately exclude exception messages, response bodies,
request headers, prompts, email contents, SQL parameters, and traceback locals.
Unknown failures may need additional targeted, redacted diagnostics; do not enable
raw payload logging to investigate them. Logs are diagnostic only and do not
change retry, delivery reconciliation, or event status behavior.

### Phase 4: bounded retry and recovery

Phase 4 supersedes the phase 3 limitations about missing recovery. Worker graph
attempts are persisted in PostgreSQL, capped at three, and retried through the
outbox after 30/120 seconds for recognized transient failures. Heartbeats,
execution tokens, task timeouts, and a periodic reconciler recover stale work
and old queued publications while preserving ticket locks and checkpoints.
Uncertain SMTP results still require an explicit audited operator decision.

Use make reconciler or the reconciler Compose service; make recover-once runs a
single recovery batch. Inspection, manual retry, and delivery reconciliation are
available through python -m jobs.recovery. See [email recovery operations](docs/email-recovery.md)
for upgrade instructions, safety limits, command examples, and the isolated
crash-injection test harness. Never enable fault injection against live jobs.

Apply Alembic revision 0003_email_recovery before restarting the updated services.
It adds recovery fields and email_recovery_action without deleting existing data.
Worker concurrency remains one; four-slot workers and capacity tuning are phase 5.
