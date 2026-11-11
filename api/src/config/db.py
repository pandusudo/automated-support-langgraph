from typing import Annotated

from fastapi import Depends
from sqlmodel import Session, SQLModel, create_engine

import models  # noqa: F401 -- register SQLModel tables
from config.settings import settings

engine = create_engine(settings.database_url.get_secret_value())


def create_db_and_tables() -> None:
    SQLModel.metadata.create_all(engine)


def get_session():
    with Session(engine) as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]
