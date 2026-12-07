"""Model and additive-migration checks for private journal entries."""

import importlib.util
from pathlib import Path

from sqlalchemy import CheckConstraint, Column, ForeignKeyConstraint

from backend.app.models import Base

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "0005_user_journal_entries.py"
)


class _OperationRecorder:
    def __init__(self):
        self.tables = {}
        self.indexes = []
        self.dropped = []

    def create_table(self, name, *items, **kwargs):
        self.tables[name] = items

    def create_index(self, name, table_name, columns, **kwargs):
        self.indexes.append((name, table_name, columns, kwargs))

    def drop_index(self, name, table_name=None):
        self.dropped.append(("index", name, table_name))

    def drop_table(self, name):
        self.dropped.append(("table", name, None))


def _migration():
    spec = importlib.util.spec_from_file_location(
        "mymoney_journal_migration",
        MIGRATION_PATH,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _foreign_key_signatures(items):
    signatures = []
    for item in items:
        if isinstance(item, Column):
            signatures.extend(
                ((item.name,), (foreign_key.target_fullname,), (foreign_key.ondelete or "").upper())
                for foreign_key in item.foreign_keys
            )
        elif isinstance(item, ForeignKeyConstraint):
            signatures.append(
                (
                    tuple(item.column_keys),
                    tuple(element.target_fullname for element in item.elements),
                    (item.ondelete or "").upper(),
                )
            )
    return sorted(signatures)


def test_journal_migration_is_additive_and_matches_model():
    migration = _migration()
    recorder = _OperationRecorder()
    migration.op = recorder

    assert migration.down_revision == "0004_user_budgets_savings_loans"
    migration.upgrade()
    assert set(recorder.tables) == {"journal_entries"}
    model_table = Base.metadata.tables["journal_entries"]
    migration_columns = [
        item for item in recorder.tables["journal_entries"] if isinstance(item, Column)
    ]
    assert [column.name for column in migration_columns] == [
        column.name for column in model_table.columns
    ]
    assert _foreign_key_signatures(model_table.constraints) == (
        _foreign_key_signatures(recorder.tables["journal_entries"])
    )
    assert model_table.c.user_id.nullable is False
    assert any(
        foreign_key.target_fullname == "users.id"
        and foreign_key.ondelete == "CASCADE"
        for foreign_key in model_table.c.user_id.foreign_keys
    )
    model_checks = {
        constraint.name
        for constraint in model_table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    migration_checks = {
        item.name
        for item in recorder.tables["journal_entries"]
        if isinstance(item, CheckConstraint)
    }
    assert migration_checks == model_checks
    assert {index.name for index in model_table.indexes} == {
        name for name, _, _, _ in recorder.indexes
    }

    migration.downgrade()
    assert len(recorder.dropped) == len(model_table.indexes) + 1
