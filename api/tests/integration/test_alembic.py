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
            conn.commit()
            command.upgrade(config, "head")
            assert (
                conn.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one()
                == "0002_email_outbox"
            )
            assert (
                conn.execute(text("SELECT content FROM document")).scalar_one()
                == "preserve"
            )
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))

        engine.dispose()
