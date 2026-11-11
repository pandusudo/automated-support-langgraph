from unittest.mock import MagicMock, Mock

import pytest

from repositories import documents, tickets


def test_document_repository_borrows_session_without_closing(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(documents, "Session", factory)
    session = Mock()
    session.get.return_value = Mock(id=7)

    result = documents.DocumentRepository(session).get_document(7)

    assert result.id == 7
    factory.assert_not_called()
    session.close.assert_not_called()
    session.commit.assert_not_called()


def test_document_repository_closes_owned_session_on_failure(monkeypatch):
    session = Mock()
    session.get.side_effect = RuntimeError("database unavailable")
    context = MagicMock()
    context.__enter__.return_value = session
    context.__exit__.return_value = False
    factory = Mock(return_value=context)
    monkeypatch.setattr(documents, "Session", factory)

    with pytest.raises(RuntimeError, match="database unavailable"):
        documents.DocumentRepository().get_document(7)

    factory.assert_called_once_with(documents.engine)
    context.__exit__.assert_called_once()


@pytest.mark.parametrize(
    "operation", ["create", "handoff", "claim", "delivered", "finalize"]
)
def test_ticket_repository_uses_borrowed_session(monkeypatch, operation):
    factory = Mock()
    monkeypatch.setattr(tickets, "Session", factory)
    session = Mock()
    session.exec.return_value.first.return_value = None
    repository = tickets.TicketRepository(session)
    arguments = {
        "create": (Mock(ticket_id="one", raw_text="help", email="a@example.com"),),
        "handoff": ("one", "review"),
        "claim": ("key", "one", "reply"),
        "delivered": ("key",),
        "finalize": ("one", {"status": "resolved"}),
    }

    getattr(repository, operation)(*arguments[operation])

    factory.assert_not_called()
    session.commit.assert_called_once()
    session.close.assert_not_called()


def test_ticket_repository_closes_owned_session_on_failure(monkeypatch):
    session = Mock()
    session.get.return_value = None
    context = MagicMock()
    context.__enter__.return_value = session
    context.__exit__.return_value = False
    factory = Mock(return_value=context)
    monkeypatch.setattr(tickets, "Session", factory)

    with pytest.raises(RuntimeError, match="Missing delivery claim"):
        tickets.TicketRepository().delivered("missing")

    factory.assert_called_once_with(tickets.engine)
    context.__exit__.assert_called_once()


def test_ticket_lock_survives_borrowed_session_commit(monkeypatch):
    session = Mock()
    connection = Mock()
    transaction = MagicMock()
    transaction.__enter__.return_value = connection
    database = Mock()
    database.begin.return_value = transaction
    monkeypatch.setattr(tickets, "engine", database)
    repository = tickets.TicketRepository(session)

    with repository.lock("one"):
        repository.claim("key", "one", "reply")
        session.commit.assert_called_once()
        transaction.__exit__.assert_not_called()

    connection.execute.assert_called_once()
    assert connection.execute.call_args.args[1] == {"id": "one"}
    transaction.__exit__.assert_called_once()
    session.close.assert_not_called()
