"""Model and additive-migration checks for budgets, savings, and loans."""

import importlib.util
from pathlib import Path

from sqlalchemy import Column, ForeignKeyConstraint

from backend.app.models import Base

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "0004_user_budgets_savings_loans.py"
)
PLANNING_TABLES = {
    "budgets",
    "savings_entries",
    "loans",
    "loan_repayments",
}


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
        "mymoney_planning_migration",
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


def test_planning_migration_is_additive_and_matches_model_ownership():
    migration = _migration()
    recorder = _OperationRecorder()
    migration.op = recorder

    assert migration.down_revision == "0003_user_finance"
    migration.upgrade()
    assert set(recorder.tables) == PLANNING_TABLES
    assert PLANNING_TABLES <= set(Base.metadata.tables)

    migration_indexes = {
        name: (table_name, kwargs)
        for name, table_name, _, kwargs in recorder.indexes
    }
    model_indexes = {
        index.name: index
        for table_name in PLANNING_TABLES
        for index in Base.metadata.tables[table_name].indexes
    }
    assert set(migration_indexes) == set(model_indexes)

    for table_name in PLANNING_TABLES:
        model_table = Base.metadata.tables[table_name]
        migration_columns = [
            item for item in recorder.tables[table_name] if isinstance(item, Column)
        ]
        assert [column.name for column in migration_columns] == [
            column.name for column in model_table.columns
        ]
        assert _foreign_key_signatures(model_table.constraints) == (
            _foreign_key_signatures(recorder.tables[table_name])
        )
        assert model_table.c.user_id.nullable is False
        assert any(
            foreign_key.target_fullname == "users.id"
            and foreign_key.ondelete == "CASCADE"
            for foreign_key in model_table.c.user_id.foreign_keys
        )

    for name, index in model_indexes.items():
        table_name, kwargs = migration_indexes[name]
        assert table_name == index.table.name
        assert bool(kwargs.get("unique", False)) is index.unique

    migration.downgrade()
    assert len(recorder.dropped) == len(model_indexes) + len(PLANNING_TABLES)
