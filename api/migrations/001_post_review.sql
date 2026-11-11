-- Run once against an existing database BEFORE starting the updated API.
BEGIN;
CREATE TABLE IF NOT EXISTS ticket (
    id SERIAL PRIMARY KEY, title VARCHAR NOT NULL, content VARCHAR NOT NULL,
    source VARCHAR, username VARCHAR
);
ALTER TABLE ticket ADD COLUMN IF NOT EXISTS ticket_id VARCHAR;
CREATE UNIQUE INDEX IF NOT EXISTS ix_ticket_ticket_id ON ticket(ticket_id);
ALTER TABLE ticket ADD COLUMN IF NOT EXISTS email VARCHAR;
ALTER TABLE ticket ADD COLUMN IF NOT EXISTS status VARCHAR;
ALTER TABLE ticket ADD COLUMN IF NOT EXISTS handoff_reason VARCHAR;
CREATE TABLE IF NOT EXISTS delivery (
    key VARCHAR PRIMARY KEY, ticket_id VARCHAR NOT NULL, status VARCHAR NOT NULL, body VARCHAR NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_delivery_ticket_id ON delivery(ticket_id);
CREATE TABLE IF NOT EXISTS ticketoutcome (ticket_id VARCHAR PRIMARY KEY, details JSON NOT NULL);
COMMIT;
