import os
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text


def test_baseline_replay_preserves_data():
    url = os.environ.get("TEST_DATABASE_URL")

    if not url:
        pytest.skip("Set TEST_DATABASE_URL")

    engine = create_engine(url)
    schema = "alembic_test_" + uuid.uuid4().hex

    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))

    try:
        with engine.connect() as conn:
            conn.execute(text(f'SET search_path TO "{schema}", public'))
            conn.commit()
            config = Config(str(Path("alembic.ini").resolve()))
            config.attributes["connection"] = conn
            command.upgrade(config, "0001_baseline")
            conn.execute(
                text(
                    "INSERT INTO document (title,content,ingestion_version) VALUES ('sentinel','preserve','structure-v1')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO delivery (key,ticket_id,status,body) VALUES ('legacy-delivery','legacy-ticket','sent','preserve-delivery')"
                )
            )
            conn.commit()
            command.upgrade(config, "0002_email_outbox")
            conn.execute(
                text(
                    "INSERT INTO email_event (id,source,event_id,ticket_id,payload_hash,sender,subject,body,status,created_at) VALUES ('legacy-event','generic','legacy-public','legacy-ticket','test-hash','test@example.com','Test','preserve-email','processing',now())"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO email_outbox (id,event_id,task_id,attempts,available_at) VALUES ('legacy-outbox','legacy-event','legacy-task',1,now())"
                )
            )
            conn.commit()
            command.upgrade(config, "head")
            row = conn.execute(
                text(
                    "SELECT body,status,attempts,revision FROM email_event WHERE id='legacy-event'"
                )
            ).one()
            assert tuple(row) == ("preserve-email", "processing", 1, 0)
            delivery = conn.execute(
                text("SELECT body,message_id FROM delivery WHERE key='legacy-delivery'")
            ).one()
            assert tuple(delivery) == ("preserve-delivery", None)
            assert (
                conn.execute(
                    text("SELECT task_id FROM email_outbox WHERE id='legacy-outbox'")
                ).scalar_one()
                == "legacy-task"
            )

            assert (
                conn.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one()
                == "0006_clarification_turns"
            )
            assert (
                conn.execute(text("SELECT content FROM document")).scalar_one()
                == "preserve"
            )
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))

        engine.dispose()
