"""Shared test helpers. Not part of the image (the Dockerfile copies only main.py and app/)."""
import os

import pytest
from sqlalchemy import MetaData, create_engine

from app import db

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

needs_postgres = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="set TEST_DATABASE_URL to a disposable Postgres"
)


def empty_test_database() -> None:
    """Drop every table in the test database (reflected, so no SQL strings)."""
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    try:
        metadata = MetaData()
        metadata.reflect(engine)
        metadata.drop_all(engine)
    finally:
        engine.dispose()
