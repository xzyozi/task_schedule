"""database.session_scope のテスト（Issue #48）。"""

from typing import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from core import database


class TrackingSession(Session):
    """close が呼ばれたかを記録するセッション。"""

    was_closed = False

    def close(self) -> None:
        self.was_closed = True
        super().close()


@pytest.fixture(autouse=True)
def tracking_session_factory(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    engine = create_engine("sqlite:///:memory:", poolclass=StaticPool, connect_args={"check_same_thread": False})
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine, class_=TrackingSession))
    yield
    engine.dispose()


def test_session_is_open_inside_and_closed_after() -> None:
    with database.session_scope() as session:
        assert isinstance(session, TrackingSession)
        assert session.was_closed is False

    assert session.was_closed is True


def test_session_is_closed_when_an_exception_is_raised() -> None:
    captured: list = []

    with pytest.raises(RuntimeError, match="boom"):
        with database.session_scope() as session:
            captured.append(session)
            raise RuntimeError("boom")

    assert captured[0].was_closed is True
