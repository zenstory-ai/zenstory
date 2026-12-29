"""PostgreSQL round trip for the user_friction_daily migration."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect
from sqlmodel import SQLModel

import models
from tests._pg_test_utils import isolated_pg_database_url, to_psycopg_sqlalchemy_url

SERVER_DIR = Path(__file__).resolve().parents[2]
REVISION = "20261229_000000"
DOWN_REVISION = "20261226_000000"
TABLE = models.UserFrictionDaily.__tablename__


def _alembic(db_url: str, *args: str) -> None:
    completed = subprocess.run(
        [sys.executable, "-P", "-m", "alembic.config", *args],
        cwd=SERVER_DIR,
        env={**os.environ, "DATABASE_URL": db_url},
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _shape(engine) -> dict:
    inspector = inspect(engine)
    return {
        "columns": {
            column["name"]: (str(column["type"]), column["nullable"]) for column in inspector.get_columns(TABLE)
        },
        "primary_key": inspector.get_pk_constraint(TABLE)["constrained_columns"],
        "foreign_keys": [
            (key["constrained_columns"], key["referred_table"]) for key in inspector.get_foreign_keys(TABLE)
        ],
        "indexes": inspector.get_indexes(TABLE),
    }


@pytest.mark.integration
@pytest.mark.slow
def test_user_friction_daily_migration_round_trip():
    with isolated_pg_database_url() as db_url:
        engine = create_engine(to_psycopg_sqlalchemy_url(db_url))
        try:
            SQLModel.metadata.create_all(engine)
            from_model = _shape(engine)
            _alembic(db_url, "stamp", "head")

            _alembic(db_url, "downgrade", DOWN_REVISION)
            tables = inspect(engine).get_table_names()
            assert TABLE not in tables
            assert "activation_event" in tables

            _alembic(db_url, "upgrade", REVISION)
            assert _shape(engine) == from_model
            # A table that startup already created is left alone.
            _alembic(db_url, "stamp", DOWN_REVISION)
            _alembic(db_url, "upgrade", REVISION)
            assert _shape(engine) == from_model
        finally:
            engine.dispose()
