# Migration rollout status

Alembic commands are implemented. Production infrastructure is not commissioned.

For an existing database: take and test a backup, apply missing legacy migrations,
then run uv run python -m config.migrations adopt. Validation must pass before
stamping the fixed baseline. Run make migrate afterward to initialize checkpoints.
New databases need only make migrate. Do not use stamp head to bypass validation.

Before deploying this API version, explicitly adopt the existing database.
Startup no longer creates tables or runs checkpoint migrations.

Migration candidates from make migration MESSAGE=description require review.
Keep released revisions immutable. Prefer additive changes, resumable backfills,
and separate contract releases. Destructive downgrade is disabled.

Future releases must explicitly define tested compatible schema revisions;
the runtime currently requires the phase 4 revision 0003_email_recovery. Test compatibility of
checkpoint library upgrades as well as application schema changes.

Production rollout still requires two API slots behind Nginx, graceful traffic
switching and draining, a serialized release pipeline, separate migration/runtime
roles, and verified pgBackRest backups plus WAL archiving to external encrypted
S3-compatible storage. Use weekly full and daily differential backups retaining
two full cycles. Verify PITR into a separate volume before enabling traffic.
Do not restore over the live volume automatically. A failed release should keep
old API traffic; never automatically downgrade schema or restore stale backups.

Nginx switching, GitHub Actions deployment, and pgBackRest provisioning are not
implemented yet. Initial WAL configuration requires a planned PostgreSQL restart.
