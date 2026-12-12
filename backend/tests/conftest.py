from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

import app.models  # noqa: F401  (registers every model on Base.metadata)
from app.core.database import Base, engine as dev_engine, get_db
from app.main import app

TEST_DB_NAME = "recovery_brain_test"


def _assert_safe_to_wipe() -> None:
    dev_name = dev_engine.url.database
    if TEST_DB_NAME == dev_name or not TEST_DB_NAME.endswith("_test"):
        raise RuntimeError(
            f"Refusing to run tests: test database {TEST_DB_NAME!r} is unsafe "
            f"(dev database is {dev_name!r})."
        )


def _ensure_test_database() -> None:
    admin_url = dev_engine.url.set(database="postgres")
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :n"),
                {"n": TEST_DB_NAME},
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{TEST_DB_NAME}"'))
    finally:
        admin.dispose()


@pytest.fixture(scope="session")
def test_engine() -> Generator[Engine, None, None]:
    _assert_safe_to_wipe()
    _ensure_test_database()
    engine = create_engine(
        dev_engine.url.set(database=TEST_DB_NAME), pool_pre_ping=True, future=True
    )
    # Fresh schema for every pytest run. This is the TEST database only.
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_session(test_engine: Engine) -> Generator[Session, None, None]:
    """A session whose commits only release a savepoint; everything is
    rolled back when the test ends."""
    connection = test_engine.connect()
    outer = connection.begin()
    session = Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        autoflush=False,
        expire_on_commit=False,
    )
    try:
        yield session
    finally:
        session.close()
        outer.rollback()
        connection.close()


@pytest.fixture()
def client(db_session: Session) -> Generator[TestClient, None, None]:
    app.dependency_overrides[get_db] = lambda: db_session
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()