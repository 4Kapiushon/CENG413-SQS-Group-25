"""Alembic environment. Migrations run only through app.migrate.run_migrations(),
which passes in a connection that already holds the migration advisory lock."""
from alembic import context

# Phase 2 sets this to the models' MetaData so `alembic revision --autogenerate` works.
target_metadata = None


def run_migrations_online() -> None:
    connection = context.config.attributes.get("connection")
    if connection is None:
        raise RuntimeError(
            "Run migrations with `python -m app.migrate`, which holds the advisory lock."
        )
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    raise RuntimeError("Offline (SQL script) migrations are not supported.")

run_migrations_online()
