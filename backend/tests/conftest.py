"""Transactional PostgreSQL fixture for tests that need the migrated APS schema."""
import os

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


@pytest.fixture
def db():
    url = os.environ.get('APS_TEST_DATABASE_URL')
    if not url:
        pytest.skip('set APS_TEST_DATABASE_URL to run PostgreSQL integration tests')
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            outer = conn.begin()
            try:
                with Session(conn, join_transaction_mode='create_savepoint') as session:
                    yield session
            finally:
                outer.rollback()
    finally:
        engine.dispose()
