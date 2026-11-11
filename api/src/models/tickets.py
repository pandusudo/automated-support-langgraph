from sqlmodel import Field, SQLModel

# Storing support tickets


class Ticket(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    title: str = Field(index=True)
    content: str
    source: str | None = Field(default=None, index=True)
    username: str | None = Field(default=None, index=True)

    ticket_id: str | None = Field(default=None, unique=True, index=True)
    email: str | None = None
    status: str | None = None
    handoff_reason: str | None = None
