# Database migrations

Alembic now owns application schema versions. Use make migrate for new databases
and pending revisions. Startup checks versions without changing schema.

Existing databases must first apply missing legacy 001/002 upgrades once, then
run uv run python -m config.migrations adopt to validate and mark the baseline.
Never replay 002 or use stamp head to bypass validation.

See ../deploy/README.md for rollout status, limitations, and recovery guidance.

Revision 0002_email_outbox adds inbound event and outbox tables without modifying
legacy rows. Already-versioned databases use make migrate; adopt refuses to reset
a versioned database.

Revision 0003_email_recovery adds attempt/liveness fields to email_event and an
operator audit table. Stop old worker/dispatcher processes gracefully before
upgrading. Existing processing events are counted as one prior attempt; existing
bodies, statuses, identities, and delivery records are retained.

Revision 0004_investigation_queue adds the investigation case table and queue
index without backfilling tickets. Revision 0005_email_threading adds delivery
Message-IDs and ordered inbound replies. Existing email events become revision
zero and existing delivery rows retain no Message-ID. Revision
0006_clarification_turns adds delivery metadata for clarification and the
conversational revision for investigations. The runtime requires 0006.
Take and verify a backup, stop background processes
gracefully, run make migrate, then restart services and check readiness. See
../README.md for current worker and recovery operations.
