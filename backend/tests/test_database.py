from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.core.config import get_settings
from app.core.database import (
    NAMING_CONVENTION,
    Base,
    create_db_engine,
    create_session_factory,
    get_db,
)


def test_base_metadata_has_naming_conventions() -> None:
    for key in ("ix", "uq", "ck", "fk", "pk"):
        assert key in Base.metadata.naming_convention
        assert Base.metadata.naming_convention[key] == NAMING_CONVENTION[key]


async def test_sqlalchemy_executes_select_1_and_detects_pgvector() -> None:
    settings = get_settings()
    engine = create_db_engine(
        settings.DATABASE_URL,
        connect_timeout=settings.DB_CONNECT_TIMEOUT_SECONDS,
    )
    session_factory = create_session_factory(engine)

    try:
        async with session_factory() as session:
            ping = await session.scalar(text("SELECT 1"))
            assert ping == 1

            ext_row = (
                await session.execute(
                    text(
                        "SELECT name, default_version "
                        "FROM pg_available_extensions WHERE name = 'vector'"
                    )
                )
            ).one_or_none()
            assert ext_row is not None
            assert ext_row[0] == "vector"
    finally:
        await engine.dispose()


async def test_get_db_rolls_back_on_exception() -> None:
    rolled_back = False

    class FakeSession:
        async def __aenter__(self) -> "FakeSession":
            return self

        async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
            return None

        async def rollback(self) -> None:
            nonlocal rolled_back
            rolled_back = True

    fake_request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(session_factory=lambda: FakeSession()))
    )

    gen = get_db(fake_request)  # type: ignore[arg-type]
    session = await anext(gen)
    assert isinstance(session, FakeSession)

    with pytest.raises(RuntimeError, match="boom"):
        await gen.athrow(RuntimeError("boom"))

    assert rolled_back is True
