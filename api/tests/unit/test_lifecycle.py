import asyncio
from unittest.mock import AsyncMock, Mock

import pytest


def test_pool_lifecycle(monkeypatch):
    import main

    pool = Mock(open=AsyncMock(), wait=AsyncMock(), close=AsyncMock())
    constructor = Mock(return_value=pool)
    saver = Mock()
    monkeypatch.setattr(main, "AsyncConnectionPool", constructor)
    monkeypatch.setattr(main, "AsyncPostgresSaver", Mock(return_value=saver))
    monkeypatch.setattr(main, "on_startup", Mock())
    monkeypatch.setattr(main, "build_graph", Mock(return_value="compiled"))
    monkeypatch.setattr(main.settings, "postgres_pooler_enabled", False)

    async def run():
        async with main.lifespan(main.app):
            pool.open.assert_called_once()
            pool.wait.assert_called_once()
            saver.setup.assert_not_called()
            assert main.app.state.graph == "compiled"
            pool.close.assert_not_called()

    asyncio.run(run())
    pool.close.assert_called_once()
    kwargs = constructor.call_args.kwargs
    assert kwargs["open"] is False
    assert kwargs["kwargs"]["autocommit"] is True
    assert kwargs["kwargs"]["row_factory"] is main.dict_row
    assert "prepare_threshold" not in kwargs["kwargs"]


def test_pool_closes_on_setup_failure(monkeypatch):
    import main

    pool = Mock(open=AsyncMock(), wait=AsyncMock(), close=AsyncMock())
    constructor = Mock(return_value=pool)
    saver = Mock()

    monkeypatch.setattr(main, "AsyncConnectionPool", constructor)
    monkeypatch.setattr(main, "AsyncPostgresSaver", Mock(return_value=saver))
    monkeypatch.setattr(
        main, "on_startup", Mock(side_effect=RuntimeError("setup failed"))
    )
    monkeypatch.setattr(main.settings, "postgres_pooler_enabled", True)

    async def run():
        async with main.lifespan(main.app):
            pytest.fail("startup should fail")

    with pytest.raises(RuntimeError, match="setup failed"):
        asyncio.run(run())

    pool.close.assert_called_once()
    assert constructor.call_args.kwargs["kwargs"]["prepare_threshold"] == 0
