# Database migrations

Alembic now owns application schema versions. Use make migrate for new databases
and pending revisions. Startup checks versions without changing schema.

Existing databases must first apply missing legacy 001/002 upgrades once, then
run uv run python -m config.migrations adopt to validate and mark the baseline.
Never replay 002 or use stamp head to bypass validation.

See ../deploy/README.md for rollout status, limitations, and recovery guidance.

Revision 0002_email_outbox adds inbound event and outbox tables without modifying
legacy rows. Already-versioned databases use make migrate; adopt refuses to reset
a versioned database. Runtime startup now requires 0002_email_outbox.
