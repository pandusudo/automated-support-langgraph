# CampaignGuard

> **Project status:** Work in progress.

CampaignGuard is a support-ticket automation backend that drafts replies from a knowledge base and routes tickets to human review or investigation. It accepts tickets through a REST API and inbound email through a webhook. Its example configuration uses a fundraising platform, with support topics for campaigns, donations, payouts, and account settings.

## What it does

- **Triage and review.** Classifies tickets by scope, urgency, and issue type. Reviewers can approve, edit, regenerate, or hand off a draft. PostgreSQL checkpoints let the workflow pause during review and resume on the same ticket.
- **Knowledge retrieval.** Extracts text from PDF and DOCX files, stores chunks and embeddings, and combines PostgreSQL full-text search with pgvector similarity search. The workflow assesses the retrieved evidence before drafting a reply.
- **Email conversations.** Matches verified replies to existing tickets, asks predefined follow-up questions on eligible email tickets, and supports opt-in auto-replies drawn from operator-approved FAQs.
- **Job and delivery recovery.** Writes incoming email and its outbox entry in one database transaction. The worker uses ticket locks and durable delivery records to handle retries. Uncertain SMTP outcomes go to operator reconciliation to avoid retrying an email that may already have been sent.

## Architecture

```mermaid
flowchart LR
    Client["API client or reviewer"] --> API["FastAPI"]
    Adapter["Inbound email adapter"] --> Webhook["Email webhook"]
    API --> Workflow["LangGraph workflow"]
    Webhook --> Outbox["PostgreSQL outbox"]
    Outbox --> Dispatcher["Dispatcher"]
    Dispatcher --> Redis["Redis"]
    Redis --> Worker["Celery worker"]
    Worker --> Workflow
    Workflow --> Store["PostgreSQL + pgvector"]
    Workflow --> SMTP["SMTP"]
```

FastAPI exposes the ticket and document endpoints and the review API. LangGraph runs the workflow, with OpenAI models for assessment, drafting, and embeddings. PostgreSQL stores tickets, checkpoints, and document data. The included Next.js app is a starter scaffold. Use the API or Swagger UI to try the support workflow.

## Run locally

You'll need Python 3.10, [uv](https://docs.astral.sh/uv/), Make, and Docker with Compose v2. Add an OpenAI API key to `api/.env` before trying ticket triage, drafting, or document upload.

Run these commands from the repository root to start the local API.

```sh
cd api
test -f .env || cp .env.example .env
make install
docker compose -f ../docker-compose.yml up -d --wait db
make migrate
make run HOST=127.0.0.1
```

Open [Swagger UI](http://127.0.0.1:8000/docs) to browse the endpoints. The readiness endpoint checks the database schema.

```sh
curl -fsS http://127.0.0.1:8000/health/ready
```

### Try the review workflow

1. In Swagger UI, upload a sample PDF or DOCX with fictional support instructions using `POST /documents/upload`.
2. Submit a ticket with `POST /tickets`, using a question the document answers and a test address such as `customer@example.com`.
3. If the ticket pauses for review, use its `thread_id` with `GET /tickets/{ticket_id}/pending` to inspect the draft or requested decision. Use the returned `interrupt_id` with `POST /tickets/{ticket_id}/resume` to continue. Configure a local SMTP sink such as MailHog before approving a send.

The direct ticket flow only needs the API and PostgreSQL. To try inbound email, follow the [local email setup](api/README.md#local-operation) for Redis, the worker, the dispatcher, and the reconciler. Use fictional tickets and documents for demos because the application sends content to OpenAI for model and embedding calls.

## Explore the code

| Area | Where to start |
| --- | --- |
| Triage, retrieval, and review routing | [LangGraph workflow](api/src/graph/graph.py) |
| Knowledge retrieval and ranking | [Document repository](api/src/repositories/documents.py) |
| Email intake, dispatch, and recovery | [Webhook contract](api/README.md#webhook-contract) and [background jobs](api/src/jobs/) |
| API configuration and request examples | [API guide](api/README.md) and [environment template](api/.env.example) |
| Database schema changes | [Migration guide](api/migrations/README.md) |

From `api/`, run `make lint` for lint and formatting checks, `make typecheck` for mypy, and `make test` for pytest. PostgreSQL and Redis integration tests are opt-in. See [API development setup](api/README.md#development) and the [test configuration notes](api/AGENTS.md#verification).

## Deployment status

The repository is set up for local development. Ticket and document endpoints currently lack application-level authentication, and the Compose configuration uses development database credentials and ports. Keep the stack on a trusted development machine and add access controls before exposing it to the internet.
