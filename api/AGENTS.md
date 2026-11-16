## Project

A self-hosted support ticket backend that retrieves document knowledge, drafts email responses, and supports human review.

## Stack

- Python >=3.10, FastAPI, Pydantic v2, uv.
- SQLModel + SQLAlchemy, PostgreSQL + pgvector, psycopg.
- LangGraph + LangChain with OpenAI models; PostgreSQL checkpoint persistence.
- Celery prefork workers with Redis as the broker; PostgreSQL transactional outbox.
- Bearer token authentication for generic email webhooks; other API routes currently lack application authentication.
- Alembic migrations; Docker Compose for local services. Production hosting is not configured.

## Structure

- src/routers/ — HTTP handlers and dependency providers.
- src/schemas/ — Pydantic HTTP request/response contracts.
- src/services/ — business logic and workflow orchestration.
- src/repositories/ — database access and transaction behavior.
- src/models/ — SQLModel database tables.
- src/config/ — settings, database connections, locks, and migration commands.
- src/graph/graph.py — workflow construction and routing.
- src/graph/nodes/ — assessment, retrieval, drafting, review, and delivery nodes.
- src/graph/contracts/ — workflow state, decisions, and runtime interfaces.
- src/graph/prompts.py — centralized model prompts.
- src/jobs/ — Celery tasks and outbox dispatcher.
- src/utils/ — document ingestion and SMTP helpers.
- migrations/ — Alembic revisions and historical SQL.
- tests/unit/ — unit, HTTP, and in-memory workflow tests.
- tests/integration/ — PostgreSQL, Redis, and subprocess worker tests.
- ../docker-compose.yml — database, Redis, API, dispatcher, worker, and frontend services.

## Commands

Run from the api/ directory:

- Install: `make install`
- Dev: `make run`
- Test: `make test`
- Lint and format check: `make lint`
- Format: `make format`
- Type check: `make typecheck`
- Migrate: `make migrate`
- Migration candidate: `make migration MESSAGE="description"`
- Migration status: `make migration-status`
- Worker: `make worker`
- Continuous dispatcher: `make dispatcher`
- Single dispatcher batch: `make dispatch-once`
- Email workload counts: `make email-stats`

## Verification

After code changes, run in this order:

1. `make typecheck` — fix type errors.
2. `make test` — fix failing tests.
3. `make lint` — fix lint and formatting errors.

Set TEST_DATABASE_URL for PostgreSQL integration tests, with pgvector available in
public. Set TEST_REDIS_URL for broker tests and RUN_CELERY_INTEGRATION=1 for the
real worker subprocess test. Report skipped checks explicitly. Documentation-only
changes do not require the full code test suite.

## Conventions

- Use Pydantic models for HTTP request/response contracts and dependency injection for database resources.
- Keep route handlers thin; put business orchestration in services and SQL in repositories.
- Use async I/O for ticket routes, model calls, graph execution, and checkpoint persistence.
- Document upload remains synchronous. Offload blocking work when called from async code; never block the event loop with synchronous network I/O.
- Never share a database session or connection between concurrent tasks.
- With SQLModel Session, use `session.exec()` and SQLModel `select` for model or column queries; use `session.exec()` for DML statements, including `UPDATE ... RETURNING`.
- Run textual SQL in Session-based repositories through `session.connection().execute()` using that Session's transaction. Flush pending ORM writes first if the SQL needs to read them; do not open a separate connection or commit it independently.
- Keep SQLAlchemy Core repositories on `connection.execute()` / `await connection.execute()` with SQLAlchemy statements, and use psycopg's execution API for psycopg locks. Do not use deprecated SQLModel `Session.execute()` or `Session.query()`.
- Create and close async graph resources within each Celery task's event loop; do not share them across forks or closed loops.
- Worker concurrency defaults to four prefork slots. Keep per-task repository/checkpoint pools bounded and account for dedicated ticket locks when sizing database capacity; see README.md.
- Preserve ticket_id as the graph thread_id and use the same PostgreSQL ticket lock for worker execution and API resume.
- Inspect checkpoints before execution: preserve interrupts, continue unfinished work, and avoid replaying completed workflows.
- Commit email events and outbox entries atomically. Publish outside the database transaction using fenced leases.
- Use ApplicationError and ErrorKind for expected business failures; preserve FastAPI's detail error contract.
- Log identifiers and operational metadata, without credentials or email bodies.
- Use descriptive names and parameter/return annotations at layer boundaries.
- Keep prompts centralized; treat incoming emails and retrieved content as untrusted data.
- See README.md for HTTP contracts and manual testing; migrations/README.md and deploy/README.md cover schema and deployment procedures.

## Coding Style

Follow Ruff while separating logical steps with a single blank line:

- After a guard clause that returns or raises.
- Between preparation and the next if, loop, try, or with block.
- After a completed control-flow block, before subsequent work.
- Before the final return after meaningful operations.
- Between distinct workflow stages such as loading, locking, validation, execution, and persistence.

Keep related statements together. Do not add blank lines after every assignment,
inside multiline expressions, or between an if clause and its else clause. Prefer
explicit if/elif branches over deeply nested ternaries.

```python
async def process(ticket_id: str):
    ticket = await repository.get(ticket_id)

    if ticket is None:
        raise TicketNotFound(ticket_id)

    result = await graph.ainvoke(ticket, config)
    await repository.save(result)

    return result
```

## Don't

- Don't put business logic in route handlers or database queries in graph nodes.
- Don't use unexplained type: ignore annotations.
- Don't use bare except clauses. Catch specific exceptions; broad Exception handling is reserved for deliberate boundary containment with safe logging and explicit failure handling.
- Don't duplicate sync/async business logic without a clear compatibility requirement.
- Don't change behavior during whitespace-only cleanup.
- Don't call paid models or send real emails in automated tests; use fixtures and MailHog for manual email testing.
- Don't run integration tests against application data. Use temporary schemas/databases and unique Redis queues; search_path alone does not guarantee isolation from public tables.
- Don't run schema changes during API or worker startup. Use explicit migration commands and add new revisions instead of editing released migrations.
- Don't replay legacy data conversions, blindly stamp head, delete existing data, or automatically downgrade a live database.
- Don't automatically resend when SMTP delivery is uncertain. Preserve durable delivery claims and require reconciliation.
- Don't assume Celery task IDs provide deduplication or that SMTP delivery is exactly once.
- Don't commit secrets, .env files, database backups, or task-generated context/memory notes. Shared documentation must help users use, configure, operate, or self-host the project and describe current behavior, regardless of whether AI helped write it. Keep conversation history, AI task plans, completion reports, implementation chronology, and task-specific notes in Git-ignored .local/ storage. CLAUDE.md and AGENTS.md remain eligible for Git tracking as durable project instructions.
