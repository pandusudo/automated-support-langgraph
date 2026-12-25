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
by older versions are not automatically reopened.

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

Use `out_of_scope` to finish without sending. Confirming in-scope resumes retrieval.
Drafts outside the approved FAQ route require separate review. The original
assessment and operator decision are recorded separately. Existing boolean-only
checkpoints retain routing; missing scope routes to confirmation rather than
rejection. No database migration is needed for these checkpoint/outcome JSON fields.

Assessment also records a `triage` object with an action, reason code, and detail.
Deterministic rules match English phrases. Model triage can flag messages in
other languages.
Routine tickets proceed to retrieval. Sensitive requests and tickets missing
customer information use staff review. In-scope suspected technical issues and
security reports open an investigation. If scope is uncertain, or a sensitive or
security ticket is classified out of scope, staff first decide scope.

### Investigation queue

An escalated ticket creates one durable case. Technical cases enter `support`;
security reports enter `security`. For a technical case created through the email
webhook, the worker sends one acknowledgment with the ticket ID after the case and
outcome are saved. Security cases and tickets created through `POST /tickets`
skip the acknowledgment. The webhook reports `completed` when processing ends.
An ambiguous SMTP result reports `needs_reconciliation` while the case remains
available to operators. The ticket retains the outcome `escalated`.

With local MailHog configured, send an email webhook for an in-scope technical
failure. Match the ticket ID in MailHog to the webhook response and the open case.
Repeat the same webhook event ID and payload to check that only one acknowledgment
was delivered. Staff can claim and close the case through the CLI below.

Apply `make migrate` before starting the updated API and worker. Run these
commands from `api/` against the same database as the worker:

```bash
export PYTHONPATH=src
uv run --locked python -m jobs.investigations list
uv run --locked python -m jobs.investigations list --destination security
uv run --locked python -m jobs.investigations show <ticket-id>
uv run --locked python -m jobs.investigations claim <ticket-id> --operator alice
uv run --locked python -m jobs.investigations close <ticket-id> --operator alice --reason "Investigation complete"
```

Only the assigned operator can close a case. Add `--engineering` to `claim`
to move a support case into engineering while claiming it. `show` includes
customer excerpts and open questions. `list` returns metadata and can filter
by status, including `--status closed`. Queue operations do not send mail.

## Prompt contracts

Relevance, query rewrite, and email generation prompts live in `graph/prompts.py`.
Empty retrieval skips model scoring. New assessments report `evidence_status` and
`relevance_reasoning` in the review payload. Sufficient evidence requires citations
from the retrieved chunks and can produce a draft for review. Empty or partial
evidence can trigger up to two query rewrites. Conflicting evidence or invalid
assessments go straight to review without a draft. The relevance score remains
available for context. Existing checkpoints without an evidence status retain
their previous routing.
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
Provider failures remain errors governed by transient retry policy. Urgency uses
explicit severity bands for review context.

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

## Inbound email processing

The generic webhook accepts email from a trusted adapter, stores it durably, and
returns without waiting for graph execution. A dispatcher publishes jobs to Redis;
Celery workers execute the graph. The adapter must forward only inbound messages
and avoid feeding application replies back into the webhook.

### Webhook contract

Set EMAIL_WEBHOOK_TOKEN in api/.env to a long random value. Blank configuration
disables the endpoints with 503. POST /webhooks/email and
GET /webhooks/email/{event_id} require Authorization: Bearer followed by that token.
Use HTTPS outside local development. Ticket and document routes currently lack
application authentication.

POST /webhooks/email accepts:

```json
{
  "event_id": "manual-email-001",
  "sender": "customer@example.com",
  "subject": "Account access",
  "body": "I cannot access my account."
}
```

The response is 202 with event_id, ticket_id, status, and a relative status_url.
A new conversation reserves a ticket_id; the worker creates its ticket and graph.
An authenticated adapter may also send `message_id`, `in_reply_to`, and
`sender_verified`. Supply the header values as single IDs in `<local@domain>`
form. Set `sender_verified: true` only after the adapter verifies the sender's
mailbox identity. The webhook token is the adapter trust boundary.

A reply reuses the ticket ID when its `in_reply_to` matches a delivered
outbound Message-ID and the verified sender matches the original sender.
The same sender or subject by itself creates a new ticket. An unknown parent
or unmatched sender also gets a separate ticket. A busy ticket or an
unconfirmed parent delivery returns 503. Retry with the same event ID and
payload. Outbound messages sent before this migration have no stored Message-ID.

Linked replies are assigned a revision and stored with their outbox entry.
The worker starts the newest revision on the existing graph thread with the
original report and up to five recent customer replies. For an active
investigation, the reply is available to its operator through
`jobs.investigations show`. Operators can also read replies in revision order with
`PYTHONPATH=src uv run --locked python -m jobs.recovery replies TICKET_ID`.
A newer reply marks an older pending response stale and attempts to send it
return 409. The same ticket lock orders reply acceptance, approval, and SMTP
claims.

Poll status_url with the same token. Status can already have advanced by the time
an existing event is returned. Supported statuses are queued, processing,
pending_review, completed, failed, and needs_reconciliation.

Event IDs are 1–200 ASCII letters, digits, dots, underscores, colons or hyphens,
starting with a letter or digit. Body must contain non-whitespace text; subject
may be empty and is limited to 1000 characters. Unknown JSON fields are rejected.
Requests are limited to 1 MiB, including chunked requests. Repeating a validated
payload returns the same identity without another outbox entry; changing its
payload while reusing the ID returns 409. Other errors include 401 invalid
credentials, 404 unknown event, 413 oversized body, and 422 invalid input. Status
responses exclude email contents, credentials, payload hashes, and internal errors.

### Automatic clarification

For eligible webhook tickets that need more customer information, the worker
sends a short set of predefined questions in English without
staff approval. For example, a vague campaign creation report can get questions
about the failing step and error text. Mixed scope, urgent, sensitive, and
security cases follow their staff routes. Solution drafts outside the approved
FAQ route require approval.

After confirmed delivery, the ticket becomes `waiting_customer`. A verified
reply resumes triage in the same ticket and earlier questions are excluded
from later rounds. There are at most two rounds. The reconciler closes a
ticket after seven days without a reply and sends no reminder. A verified
late reply reopens triage. Use MailHog to check the question and forward a
webhook reply with the outbound Message-ID as `in_reply_to`.

### Approved FAQ auto-replies

`AUTO_REPLY_ENABLED` defaults to `false`. With it enabled, the webhook worker can
send an answer from `AUTO_REPLY_FAQS` without per-ticket staff approval. The
ticket must be clearly in scope, routine, and below urgency 50. Its complete
text must match an approved question after case and whitespace normalization.
Include the subject in the approved text if the webhook supplies one. Later
turns require an approved match for the complete conversation. A conversation
that exceeds the triage context limit goes through the ordinary graph.

The relevance assessment must report sufficient coverage at 100 and cite a
retrieved chunk with the configured SHA-256 hash. The chunk must contain the
approved answer, with only whitespace differences allowed. The worker sends
that configured text. An unlisted question, changed source, or insufficient
assessment follows the ordinary graph. Review source conditions before approving
an answer. Turn the flag off and recreate the worker to return to review. The
worker rechecks approval before claiming a queued send.

To try it with MailHog:

1. Upload a test PDF or DOCX containing the sentence
   `Open the Campaigns page to view and manage your campaigns.` using
   `POST /documents/upload`. Copy the resulting document ID.
2. Hash the exact stored chunk containing that sentence. Replace `123` with the
   document ID and use the hash printed for the relevant chunk.

   ```bash
   curl -fsS http://localhost:8000/documents/123/chunks |
     python3 -c 'import hashlib, json, sys; print(*(hashlib.sha256(row["content"].encode()).hexdigest() for row in json.load(sys.stdin)), sep="\n")'
   ```

3. Add these values to `api/.env` and recreate the webhook worker. Replace
   `CHUNK_HASH` with the hash from step 2.

   ```dotenv
   AUTO_REPLY_ENABLED=true
   AUTO_REPLY_FAQS='[{"questions":["Where can I manage my campaigns?"],"answer":"Open the Campaigns page to view and manage your campaigns.","source_sha256":"CHUNK_HASH"}]'
   ```

4. Submit an authenticated email webhook with an empty subject and
   `Where can I manage my campaigns?` as the body. Use the same event ID and
   payload for a retry. When the assessment passes, expect `completed` and
   exactly one email in MailHog without calling `/resume`.

### Dispatcher, broker, and worker

PostgreSQL commits email_event and email_outbox in one transaction. Redis being
unavailable does not prevent webhook acceptance. The dispatcher polls every two
seconds, claims a 30-second outbox lease, publishes the internal event ID to the
inbound_email queue, and records publication. Failed publication becomes eligible
again after 30 seconds; abandoned leases expire. Batches default to 20 entries.

The Celery task is jobs.process_email, with JSON kwargs containing only the
internal event ID. Task IDs support tracing, not deduplication. Publishing can
happen twice after a crash, so workers inspect checkpoints and use ticket locks
and delivery claims before proceeding.

Workers default to four prefork slots with prefetch one per slot. Configure
CELERY_WORKER_CONCURRENCY (1–32) to change capacity; an explicit Celery CLI
--concurrency flag takes precedence. Each task creates and closes its own event
loop, repository engine, and checkpoint pool. Resources are never shared across
forks or closed event loops.

WORKER_DB_POOL_SIZE defaults to 2 (range 2–10), with zero overflow.
WORKER_CHECKPOINT_POOL_SIZE defaults to 2 (range 1–10). Pool acquisition timeouts
are ten seconds. Reserve approximately 24 PostgreSQL connections for a four-slot
worker with these defaults, including dedicated ticket locks and retained schema
check connections. API, dispatcher, reconciler, and maintenance need additional
headroom. This is not a global connection cap. More worker instances multiply
resource use; model and SMTP limits also constrain throughput. There is no
distributed provider quota limiter.

A worker uses the same PostgreSQL ticket lock as HTTP resume. It includes subject
and body in ticket content and preserves ticket_id as the graph thread_id.
Existing interrupts become pending_review; completed workflows are not replayed.
Unfinished workflows continue from checkpoints. A duplicate while the ticket is
locked returns busy without starting another graph. Human review releases the
worker slot; pending/resume endpoints continue the workflow on the API. Successful
resumes synchronize event status.

### Local operation

Configure EMAIL_WEBHOOK_TOKEN, OPENAI_API_KEY, and local SMTP in api/.env.
SMTP must be reachable from the worker container; localhost inside Docker refers
to that container. The existing Compose override uses host.docker.internal for
host-run MailHog. MailHog must be started separately. Use its UI at
http://localhost:8025 to inspect test deliveries.

Apply make migrate explicitly before starting an updated runtime. The required
schema revision is 0006_clarification_turns; startup validates it and does not migrate.
See [migration procedures](migrations/README.md) for existing installations.

From api/:

```bash
docker compose -f ../docker-compose.yml up -d db redis
docker compose -f ../docker-compose.yml up -d --build dispatcher worker reconciler
make run
```

These commands use the host API. Start the Compose api service instead if running
API entirely in Docker; do not bind two APIs to the same port. A running worker
consumes the existing backlog and may call paid models or send emails. Use
SIGTERM/warm shutdown and preserve volumes when updating services.

For host-run background processes, run make dispatcher, make worker, and
make reconciler in separate terminals. make dispatch-once publishes one batch;
make recover-once inspects one recovery batch.

Redis is exposed at localhost:6380 by default. Set REDIS_PORT in the Compose
environment and match CELERY_BROKER_URL for host commands when overriding it.
Containers use redis://redis:6379/0. Redis uses a named volume, AOF every second,
and noeviction; persistence is not a zero-data-loss guarantee.

### Retry and delivery reconciliation

Graph attempts are persisted in PostgreSQL, capped at three automatic attempts,
and retried through the outbox after 30/120 seconds for recognized transient
failures. Query rewrites, model-node retries, and reviewer-requested regeneration
have separate purposes and limits.

Heartbeat updates run every 15 seconds. The reconciler checks every 60 seconds
for stale processing events (60 seconds without liveness) and published queued
events older than 20 minutes. It must acquire the ticket lock and inspect
checkpoints and delivery claims before requeueing or updating status. Execution
tokens reject stale worker writes. Graph execution has a 500-second deadline;
Celery soft/hard limits are 540/600 seconds and broker visibility is 900 seconds.

Delivery claims are persisted before SMTP. If SMTP acceptance is uncertain,
needs_reconciliation blocks automatic resend. Check MailHog/provider records,
record an explicit delivery decision, and request retry separately. Never infer
not-sent merely from a missing success log. SMTP delivery is not exactly once.

Commands use the public webhook event ID; DELIVERY_KEY comes from inspect:

```bash
uv run --locked python -m jobs.recovery inspect EVENT_ID
uv run --locked python -m jobs.recovery reconcile EVENT_ID --delivery-key DELIVERY_KEY --decision sent --note "Confirmed in provider records"
uv run --locked python -m jobs.recovery reconcile EVENT_ID --delivery-key DELIVERY_KEY --decision not-sent --note "Verified no delivery occurred"
uv run --locked python -m jobs.recovery retry EVENT_ID --note "Corrected configuration and checked delivery"
```

Choose one reconciliation decision based on evidence; do not run both examples.
Reconciliation alone sends nothing. Exhausted attempts require explicit
--reset-attempts on retry. Retry and reconciliation decisions are audited.
Notes must contain 1–500 characters without secrets or email contents. Recovery
operations currently use the CLI; there is no admin recovery API or dashboard.

### Monitoring

make email-stats prints durable event counts, oldest queued age, unpublished/ready
outbox counts, and stale candidates. It performs no graph execution or send.
Ready outbox rows are due without an active lease; unpublished also includes
scheduled retries and leased rows. Oldest queued age starts at original event
creation, including retry waiting. These live database counts can change between
queries; they are not Redis queue depth or historical latency metrics.

Worker INFO logs include task/internal-event IDs, PID, status, and duration_ms.
Graph logs add ticket_id and persisted attempt number. Task duration includes
resource setup; graph duration is per invocation, not total waiting across reviews
and retries. A killed process may not emit a finish log. Inspect maps the public
event ID to the internal ID and ticket_id.

### Manual checks

1. Submit three authenticated webhooks close together with distinct event IDs.
   Expect 202 responses with separate ticket IDs and status URLs. Different
   tickets can execute simultaneously on different worker PIDs; fast processing
   may finish between polls.
2. Repeat an identical webhook. Expect the same identity and no additional send.
   Change its body with the same ID and expect 409; omit the token and expect 401.
3. If a ticket pauses, use GET pending and POST resume with its current kind and
   interrupt_id. Other tickets continue while it waits for a reviewer.
4. Inspect MailHog and make email-stats. Outcome depends on scope/risk decisions:
   out-of-scope workflows complete without SMTP. Enabled, eligible FAQs can send
   their approved answers. Other drafts pause for review. Webhook acceptance does not
   promise a classification.
5. Follow worker logs and restart the worker after code/configuration changes;
   Celery does not reload them automatically.

Automated tests replace model and SMTP calls. PostgreSQL tests require an isolated
TEST_DATABASE_URL with pgvector; broker tests use TEST_REDIS_URL and unique queues.
Set RUN_CELERY_INTEGRATION=1 for real worker overlap, crash/recovery, and resume
checks. Never point test/fault fixtures at application data.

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
